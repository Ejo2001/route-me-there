/* Typed client for the RMT backend. All admin calls rely on the HttpOnly session cookie. */
import type { ProviderMatrix } from "@/lib/providers";

export type ProviderType =
  | "llamacpp"
  | "vllm"
  | "ollama"
  | "strata"
  | "openai_compat"
  | "openai"
  | "anthropic"
  | "gemini"
  | "piper"
  | "voicebox"
  | "whispercpp"
  | "tei"
  | "infinity";
/** What a backend server may be sent (see lib/media.ts). */
export type Capability = "chat" | "completions" | "embeddings" | "classify" | "stt" | "tts" | "image" | "video";
export type BackendStatus = "ONLINE" | "OFFLINE" | "WAKING" | "DEGRADED";
export type RoutingMode = "PRIMARY_FALLBACK" | "RACE_FASTEST" | "LOAD_BALANCE" | "BALANCER";
export type OfflinePolicy = "FAIL_IMMEDIATELY" | "WAKE_ON_DEMAND" | "FALLBACK_MODEL";
export type UserRole = "admin" | "user";

/** Resource ACL wildcard: every backend / every model. */
export const ACL_ALL = "*";

export interface User {
  id: number;
  username: string;
  role: UserRole;
  is_active: boolean;
  can_create_keys: boolean;
  can_manage_routes: boolean;
  can_manage_backends: boolean;
  /** Backend ids (as strings) or ["*"]. */
  allowed_backends: string[];
  /** Model names or ["*"]. */
  allowed_models: string[];
  rate_limit_rpm: number | null;
  rate_limit_rph: number | null;
  rate_limit_rpd: number | null;
  token_limit_hour: number | null;
  token_limit_day: number | null;
  token_limit_week: number | null;
  token_limit_month: number | null;
  created_at: string;
  updated_at: string | null;
  last_login_at: string | null;
  /** Where the account's picture is served (`/api/avatars/…`), or null. Show it through `avatarSrc`. */
  avatar_url?: string | null;
}

export interface UserUsage {
  requests_last_minute: number;
  requests_last_hour: number;
  requests_last_day: number;
  tokens_last_hour: number;
  tokens_last_day: number;
  tokens_last_week: number;
  tokens_last_month: number;
  requests_total: number;
  /** All-time spend: prompt (input) + completion (output) = total. */
  prompt_tokens_total: number;
  completion_tokens_total: number;
  tokens_total: number;
  api_keys: number;
}

export interface UserWithUsage extends User {
  usage: UserUsage;
}

export interface UserInput {
  username: string;
  password: string;
  role: UserRole;
  is_active: boolean;
  can_create_keys: boolean;
  can_manage_routes: boolean;
  can_manage_backends: boolean;
  allowed_backends: string[];
  allowed_models: string[];
  rate_limit_rpm: number | null;
  rate_limit_rph: number | null;
  rate_limit_rpd: number | null;
  token_limit_hour: number | null;
  token_limit_day: number | null;
  token_limit_week: number | null;
  token_limit_month: number | null;
}

export type UserPatch = Partial<Omit<UserInput, "username" | "password">>;

export interface Backend {
  id: number;
  name: string;
  provider_type: ProviderType;
  base_url: string;
  health_check_path: string;
  status: BackendStatus;
  last_latency_ms: number | null;
  last_checked_at: string | null;
  wol_enabled: boolean;
  mac_address: string | null;
  broadcast_ip: string;
  wol_port: number;
  wol_webhook_url: string | null;
  wol_timeout_seconds: number;
  wol_check_interval_seconds: number;
  is_enabled: boolean;
  /**
   * Concurrency limit: at most this many requests reach the server at once. The next ones go to a fallback / another
   * group member, or wait in the gateway's queue (first come first served) until a slot frees. null = unlimited.
   */
  max_concurrent_requests?: number | null;
  /** Model ids this server reported; smart auto-routing makes every one of them reachable at /v1. */
  discovered_models: string[];
  models_synced_at: string | null;
  /** What RMT may send it: the stored capabilities, or its provider's default (chat, completions, embeddings). */
  capabilities?: Capability[];
  /** Model / voice names listed by hand (servers without a model list, e.g. whisper.cpp); routed like discovered ones. */
  manual_models?: string[] | null;
  /** True when the health check path was set by hand (it is then probed for every provider); absent otherwise. */
  health_check_path_custom?: boolean;
  has_api_key: boolean;
  has_webhook_token: boolean;
  created_at: string;
  updated_at: string;
  /** Picture shown for this server on the topology and in the builder (`/api/avatars/…`), or null. */
  avatar_url?: string | null;
}

export interface BackendInput {
  name: string;
  provider_type: ProviderType;
  base_url: string;
  health_check_path: string;
  wol_enabled: boolean;
  mac_address: string | null;
  broadcast_ip: string;
  wol_port: number;
  wol_webhook_url: string | null;
  wol_timeout_seconds: number;
  wol_check_interval_seconds: number;
  is_enabled?: boolean;
  max_concurrent_requests?: number | null;
  /** null = the provider's default capabilities. */
  capabilities?: Capability[] | null;
  manual_models?: string[] | null;
  /** The health check path was set by hand (probed for every provider); false = the provider's own check. */
  health_check_path_custom?: boolean;
  api_key?: string | null;
  wol_webhook_token?: string | null;
}

export interface BackendTestConfig {
  provider: ProviderType;
  base_url: string;
  health_check_path?: string | null;
  health_check_path_custom?: boolean;
  api_key?: string | null;
  backend_id?: number | null;
}

export interface BackendTestConfigResult {
  ok: boolean;
  status: BackendStatus;
  latency_ms: number | null;
  detail: string;
  discovered_models: string[];
  /** The server answered but listing its models failed (why); null / absent otherwise. */
  discovery_error?: string | null;
}

/** Advanced Settings of one target: "override" always replaces what the client sent, "default" only fills it in. */
export type SettingMode = "default" | "override";
export type ThinkingLevel = "off" | "low" | "medium" | "high";
export type ParamName = "temperature" | "top_p" | "top_k" | "min_p" | "max_tokens" | "presence_penalty" | "frequency_penalty" | "repetition_penalty" | "seed" | "stop";
export interface ParamSetting {
  name: ParamName;
  value: number | string | string[];
  mode: SettingMode;
}
export interface ThinkingSetting {
  level: ThinkingLevel;
  mode: SettingMode;
}
export interface CustomHeader {
  name: string;
  /** The new value, or the mask (`lib/advanced.MASK`) to keep the stored one. Stored values are never returned. */
  value: string;
  /** Where a masked value is stored ("<rule id>:<slot>"); sent back with the mask to keep that value. */
  ref?: string | null;
}
/**
 * Per-target Advanced Settings (primary, fallback, every race / group / load balancer member): generation
 * parameters, thinking, an extra body merged into the upstream request and custom headers (encrypted at rest).
 */
export interface TargetSettings {
  v?: 1;
  params?: ParamSetting[];
  thinking?: ThinkingSetting | null;
  extra_body?: Record<string, unknown> | null;
  headers?: CustomHeader[];
}

export interface RaceTarget {
  id?: number;
  backend_id: number;
  upstream_model_name: string;
  priority_weight: number;
  wake_if_sleeping: boolean;
  backend_name?: string | null;
  params?: TargetSettings | null;
}

export interface Route {
  id: number;
  public_model_name: string;
  routing_mode: RoutingMode;
  primary_backend_id: number | null;
  primary_upstream_model: string | null;
  fallback_backend_id: number | null;
  fallback_upstream_model: string | null;
  offline_policy: OfflinePolicy;
  fallback_wake_primary: boolean;
  fallback_wake_if_sleeping: boolean;
  is_enabled: boolean;
  /** Visual builder workspace / group tab (organisational only). */
  workspace: string;
  race_targets: RaceTarget[];
  /** RACE_FASTEST win condition. */
  race_strategy: RaceStrategy;
  /** Timeout switch: the primary must answer within this many seconds, else the fallback takes over. */
  timeout_seconds: number | null;
  /** Legacy (the model-list Load Balancer was dropped): always empty. */
  balanced_models?: string[];
  primary_backend_name: string | null;
  fallback_backend_name: string | null;
  /** Advanced Settings of the primary / fallback target (header values masked). */
  primary_params?: TargetSettings | null;
  fallback_params?: TargetSettings | null;
  /** "Applies to": the endpoint kinds (capabilities) this rule routes; absent = every endpoint. */
  applies_to?: Capability[] | null;
  created_at: string;
  updated_at: string;
}

/** PUT /api/admin/routes/group: every rule of `public_model_name`, saved together (or nothing is). */
export interface RouteGroupInput {
  public_model_name: string;
  rules: Array<RouteInput & { id?: number }>;
  delete?: number[];
}
export interface RouteGroupResult {
  public_model_name: string;
  /** The saved rules, in the order of the request's `rules`. */
  rules: Route[];
  deleted: number[];
}

export interface RouteInput {
  public_model_name: string;
  routing_mode: RoutingMode;
  primary_backend_id: number | null;
  primary_upstream_model: string | null;
  fallback_backend_id: number | null;
  fallback_upstream_model: string | null;
  offline_policy: OfflinePolicy;
  fallback_wake_primary: boolean;
  fallback_wake_if_sleeping: boolean;
  is_enabled: boolean;
  workspace?: string;
  race_targets: Array<{ backend_id: number; upstream_model_name: string; priority_weight: number; wake_if_sleeping: boolean; params?: TargetSettings | null }>;
  race_strategy?: RaceStrategy;
  timeout_seconds?: number | null;
  balanced_models?: string[];
  /** Left out: the server keeps what is stored; null clears them. */
  primary_params?: TargetSettings | null;
  fallback_params?: TargetSettings | null;
  /** Endpoint kinds the rule routes; null = every endpoint. Left out: the server keeps what is stored. */
  applies_to?: Capability[] | null;
}

/** How a race is won: first complete answer (default), first generated token, or first HTTP 200 ("ping"). */
export type RaceStrategy = "complete" | "token" | "ping";
export const RACE_STRATEGIES: Array<{ value: RaceStrategy; label: string; hint: string }> = [
  { value: "complete", label: "Fastest Complete Answer (Full Generation)", hint: "Every server generates the whole answer; the first one to finish is returned, the slower ones are cancelled." },
  { value: "token", label: "Fastest First Token (First Visible Content)", hint: "The first server to produce text wins and streams on; the others are cancelled at once." },
  { value: "ping", label: "Fastest First Ping (Connection / Header)", hint: "The first server to answer HTTP 200 wins and streams on; the others are cancelled at once." },
];

export type DatabaseEngine = "sqlite" | "postgresql" | "mysql";

export interface DatabaseConfig {
  engine: DatabaseEngine;
  host?: string | null;
  port?: number | null;
  database?: string | null;
  username?: string | null;
  password?: string | null;
  uri?: string | null;
}

export interface DatabaseTestResult {
  ok: boolean;
  engine: DatabaseEngine;
  detail: string;
  server_version: string | null;
  latency_ms: number | null;
}

export interface SetupStatus {
  needs_setup: boolean;
  database_url_forced: boolean;
  database_engine: DatabaseEngine;
}

/** GET /api/version: what the server runs (the web UI's own version is `APP_VERSION`, lib/version.ts). */
export interface VersionInfo {
  version: string;
  /** The commit the image was built from (RMT_GIT_SHA), "dev" for a source checkout. */
  git_sha: string;
}

export interface SetupInput {
  username: string;
  password: string;
  gateway_name: string;
  database: DatabaseConfig;
}

export interface GatewaySettings {
  name: string;
  endpoint_slug: string | null;
  api_paths: string[];
  public_base_url: string | null;
  allow_v1_on_admin_port: boolean;
  require_api_keys: boolean;
  /** Responses carry the model name the client asked for even when a rule remapped it upstream. */
  emulate_requested_model: boolean;
  log_chat_content: boolean;
  /** The default "Smart Auto-Routing" rule; off = only models with an explicit rule are routed. */
  smart_auto_routing_enabled: boolean;
  kiosk_enabled: boolean;
  kiosk_show_users: boolean;
  /** Users ticked to be shown on the kiosk; everyone else is hidden. */
  kiosk_shown_users: number[];
  kiosk_show_keys: boolean;
  kiosk_hidden_keys: number[];
  kiosk_show_models: boolean;
  kiosk_show_tags: boolean;
  /** "Show Hardware Metrics on Kiosk": the gateway host's CPU / memory on the kiosk (off by default). */
  kiosk_show_hardware: boolean;
  /** The kiosk zooms itself to keep every node framed (on a node-count change and every 10 s). */
  kiosk_auto_fit: boolean;
  /** "Max Connection Visuals": curved lanes drawn per hop (admin topology and kiosk); beyond it "+N more". */
  topology_max_lanes: number;
  kiosk_passcode_set: boolean;
  kiosk_passcode_set_at: string | null;
  admin_port: number;
  admin_tls: boolean;
  api_port: number | null;
  api_tls: boolean;
  api_enabled: boolean;
  database_engine: DatabaseEngine;
  database_url_forced: boolean;
  updated_at: string | null;
}

export interface GatewaySettingsPatch {
  name?: string;
  endpoint_slug?: string | null;
  public_base_url?: string | null;
  allow_v1_on_admin_port?: boolean;
  require_api_keys?: boolean;
  emulate_requested_model?: boolean;
  log_chat_content?: boolean;
  smart_auto_routing_enabled?: boolean;
  kiosk_enabled?: boolean;
  kiosk_show_users?: boolean;
  kiosk_shown_users?: number[];
  kiosk_show_keys?: boolean;
  kiosk_hidden_keys?: number[];
  kiosk_show_models?: boolean;
  kiosk_show_tags?: boolean;
  kiosk_show_hardware?: boolean;
  kiosk_auto_fit?: boolean;
  topology_max_lanes?: number;
}

/** Public kiosk state (GET /api/kiosk/status). */
export interface KioskStatus {
  enabled: boolean;
  passcode_set: boolean;
  unlocked: boolean;
  gateway_name: string;
}

/** Read-only topology for an unlocked kiosk, already stripped of everything the admin hid. */
export interface KioskTopologyData {
  gateway_name: string;
  show_users: boolean;
  show_keys: boolean;
  show_models: boolean;
  auto_fit: boolean;
  /** "Show Cable Labels on Kiosk" (GatewaySettings.kiosk_show_tags, default off). */
  show_tags?: boolean;
  /** "Show Hardware Metrics on Kiosk" (GatewaySettings.kiosk_show_hardware, default off). */
  show_hardware?: boolean;
  /** Curved lanes drawn per hop (GatewaySettings.topology_max_lanes). */
  max_lanes?: number;
  backends: Array<{ id: number; name: string; provider_type: ProviderType; status: BackendStatus; latency_ms: number | null; wol_enabled: boolean; last_checked_at: string | null }>;
  users: Array<{ id: number; username: string }>;
  keys: Array<{ id: number; name: string; is_active: boolean; user_id: number | null }>;
  models_by_backend: Record<string, string[]>;
  total_models: number;
  stats: Stats;
}

export interface ApiKey {
  id: number;
  name: string;
  key_prefix: string;
  display_key: string;
  user_id: number | null;
  username: string | null;
  is_active: boolean;
  allowed_models: string[];
  allowed_backends: string[];
  full_access: boolean;
  max_uses: number | null;
  uses_count: number;
  rate_limit_rpm: number | null;
  rate_limit_rpd: number | null;
  token_limit_day: number | null;
  token_limit_month: number | null;
  expires_at: string | null;
  expired: boolean;
  tokens_last_day: number;
  tokens_last_month: number;
  /** All-time spend through this key: prompt (input) + completion (output) = total. */
  prompt_tokens_total: number;
  completion_tokens_total: number;
  tokens_total: number;
  requests_total: number;
  /** Latest caller address and the unique recent ones (most recent first). */
  last_ip: string | null;
  recent_ips: ClientIp[];
  /** What an admin set on this key for its owner (absent on older servers). */
  admin_limits?: AdminKeyLimits;
  created_at: string;
  last_used_at: string | null;
}

/**
 * What an admin set on a key owned by another account. It binds the owner: limits only go down, the expiry only
 * earlier, models and servers only shrink, and an admin's pause holds (the server refuses anything else with 403).
 */
export interface AdminKeyLimits {
  is_active?: boolean;
  allowed_models?: string[];
  allowed_backends?: string[];
  max_uses?: number | null;
  rate_limit_rpm?: number | null;
  rate_limit_rpd?: number | null;
  token_limit_day?: number | null;
  token_limit_month?: number | null;
  expires_at?: string | null;
}

/** How an admin's choices bind a key's owner: `paused` = only an admin can enable it, `bound` = anything at all. */
export function adminKeyLock(key: Pick<ApiKey, "admin_limits">): { paused: boolean; bound: boolean } {
  const limits = key.admin_limits ?? {};
  const paused = limits.is_active === false;
  const numbers = [limits.max_uses, limits.rate_limit_rpm, limits.rate_limit_rpd, limits.token_limit_day, limits.token_limit_month];
  const lists = [limits.allowed_models, limits.allowed_backends];
  const bound = paused || Boolean(limits.expires_at) || numbers.some((v) => v !== null && v !== undefined) || lists.some((l) => l !== undefined && !l.includes("*"));
  return { paused, bound };
}

export interface ClientIp {
  ip: string;
  last_seen: string | null;
}

export interface ApiKeyCreated extends ApiKey {
  raw_key: string;
}

export interface ApiKeyInput {
  name: string;
  is_active: boolean;
  allowed_models: string[];
  allowed_backends: string[];
  max_uses: number | null;
  rate_limit_rpm: number | null;
  rate_limit_rpd: number | null;
  token_limit_day: number | null;
  token_limit_month: number | null;
  expires_at: string | null;
  user_id?: number | null;
}

export type ApiKeyPatch = Partial<Omit<ApiKeyInput, "user_id">> & { reset_uses?: boolean };

export interface RequestLogEntry {
  id: number;
  timestamp: string;
  public_model_name: string;
  /** What the client asked for (same as public_model_name) and the model that actually answered. */
  requested_model: string;
  upstream_model: string | null;
  routing_mode: string;
  routed_backend_id: number | null;
  routed_backend_name: string | null;
  fallback_used: boolean;
  race_candidates_count: number;
  wol_triggered: boolean;
  status_code: number;
  ttft_ms: number | null;
  total_duration_ms: number | null;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  tokens_estimated: boolean;
  api_key_id: number | null;
  api_key_name: string | null;
  user_id: number | null;
  username: string | null;
  request_id: string | null;
  client_ip: string | null;
  /** The emulation the request came through ("ollama", "wyoming"); null = /v1 or the live test. */
  source?: string | null;
  /** A streamed-speech session's per-sentence calls. */
  detail?: SpeechSessionDetail | null;
  endpoint: string;
  streamed: boolean;
  has_content: boolean;
  request_content: string | null;
  response_content: string | null;
}

/** One upstream call of a streamed-speech session (Wyoming): counts, timings, sizes and formats, never text. */
export interface SpeechSegment {
  backend: string | null;
  upstream_model: string | null;
  status: number;
  fallback: boolean;
  /** "hit": the server of the reply's first sentence answered again; "miss": another one did; null: the first sentence. */
  affinity: "hit" | "miss" | null;
  ttft_ms: number | null;
  duration_ms: number | null;
  chars: number | null;
  audio_bytes: number | null;
  converted?: { from: AudioFormat; to: AudioFormat };
}

export interface AudioFormat {
  rate: number;
  width: number;
  channels: number;
}

export interface SpeechSessionDetail {
  kind: "tts_session";
  count: number;
  failures: number;
  segments: SpeechSegment[];
  /** Why the reply ended early (session_too_long, quota_exceeded, ...). */
  stopped?: string;
}

// ---------------------------------------------------------------- emulated providers
export type EmulationKind = "ollama" | "wyoming";
export type EmulationAuth = "none" | "api_key";

export interface EmulationStatus {
  kind: EmulationKind;
  replica: string;
  state: "off" | "listening" | "error" | "stopping";
  address: string | null;
  port: number | null;
  error: string | null;
  since: number | null;
  active_connections: number;
  /** The last connection refused before anything was read (`code` "not_allowed": the allow-list, "busy": a connection
   * cap), or the last request refused (Ollama: a missing or invalid key, a model not permitted, ...; with its HTTP
   * `status`). `code` is absent from a replica running an older build. */
  last_rejected: { ip: string; at: number; reason: string; code?: string; status?: number } | null;
}

export interface OllamaOptions {
  v: number;
  max_connections: number;
  max_connections_per_address: number;
  max_body_mb: number;
}

export interface WyomingOptions {
  v: number;
  stt_model: string;
  stt_languages: string[];
  tts_languages: string[];
  default_speaker: string;
  voice_speakers: Record<string, string[]>;
  synthesize_streaming: boolean;
  max_audio_seconds: number;
  max_text_chars: number;
  max_sentence_chars: number;
  max_session_sentences: number;
  idle_timeout_s: number;
  session_idle_timeout_s: number;
  max_connection_s: number;
  max_connections: number;
}

export interface Emulation {
  kind: EmulationKind;
  label: string;
  enabled: boolean;
  bind_host: string;
  port: number;
  default_port: number;
  allow_cidrs: string[];
  auth_mode: EmulationAuth;
  auth_modes: EmulationAuth[];
  acting_kind: "user" | "key" | null;
  acting_user_id: number | null;
  acting_api_key_id: number | null;
  acting_name: string | null;
  /** The acting user is an admin: no model ACL and no quota applies. */
  acting_unrestricted: boolean;
  /** The acting user or key was deleted: every request is refused until another is chosen. */
  identity_missing: boolean;
  options: OllamaOptions | WyomingOptions;
  /** This replica first, then every other replica heard from recently. */
  status: EmulationStatus[];
  updated_at: string | null;
}

/** What an emulation offers a client running as one user or API key (the card's preview). */
export interface EmulationVisible {
  /** "the API key 'HA'", "the user 'homeassistant'". */
  identity: string;
  /** Why every request of that identity would be refused (a paused key, a disabled account), or null. */
  refused: string | null;
  /** Capability -> names as the client is told them: Ollama `chat`, Wyoming `stt` and `tts`. */
  models: Record<string, string[]>;
}

export interface EmulationList {
  emulations: Emulation[];
  replica: string;
}

export interface EmulationPatch {
  enabled?: boolean;
  bind_host?: string;
  port?: number;
  allow_cidrs?: string[];
  auth_mode?: EmulationAuth;
  acting_kind?: "user" | "key" | null;
  acting_user_id?: number | null;
  acting_api_key_id?: number | null;
  options?: Partial<OllamaOptions> | Partial<WyomingOptions>;
}

export interface RequestLogPage {
  items: RequestLogEntry[];
  total: number;
  limit: number;
  offset: number;
}

export interface Stats {
  active_connections: number;
  requests_last_minute: number;
  requests_last_5m: number;
  avg_ttft_ms: number | null;
  backends_online: number;
  backends_total: number;
  race_wins: number;
  fallbacks: number;
  wol_triggers: number;
  error_count_last_5m: number;
  requests_total: number;
  tokens_total: number;
  prompt_tokens_total: number;
  completion_tokens_total: number;
  requests_by_backend: Record<string, number>;
  requests_by_api_key: Record<string, number>;
  requests_by_user: Record<string, number>;
  /** Requests without an API key and without an owning user (the "Anonymous clients" card). */
  requests_anonymous?: number;
  tokens_by_api_key?: Record<string, TokenBreakdown>;
  tokens_by_user?: Record<string, TokenBreakdown>;
}

export interface TokenBreakdown {
  prompt: number;
  completion: number;
  total: number;
}

/** Final result of a visual-builder test request (see POST /api/admin/routes/test). */
export interface RouteTestResult {
  request_id: string;
  requested_model: string;
  status_code: number | null;
  error?: string;
  backend?: string | null;
  backend_id?: number | null;
  upstream_model?: string | null;
  routing_mode?: string | null;
  fallback_used?: boolean | null;
  ttft_ms?: number | null;
  duration_ms?: number | null;
  prompt_tokens?: number | null;
  completion_tokens?: number | null;
  total_tokens?: number | null;
  /** The endpoint the test went through (chat, classify, audio.speech, images.generations, audio.transcriptions). */
  endpoint?: string;
  /** classify: one entry per input (the label, and the probabilities in class order; `labels` when the server names them). */
  classification?: Array<{ index: number; label: string; probs?: number[]; num_classes?: number; labels?: string[] }>;
  /** tts: the audio, base64. */
  audio?: { content_type: string; b64: string; bytes: number };
  /** image: the first image, base64 (`url_withheld`: the server answered a URL, which is never loaded). */
  image?: { content_type?: string; b64?: string; url_withheld?: boolean; count: number };
  /** stt: the transcript. */
  transcript?: string;
}

/** What the live test sends: chat, or one of the other endpoints (speech to text uploads a file: `runTranscribeTest`). */
export type TestMode = "chat" | "classify" | "tts" | "image";

/** Engine event of a test request (ROUTE_DECISION, FALLBACK, WAKING, STREAM_STARTED, ...). */
export interface RouteTestEvent {
  type: string;
  backend_id?: number | null;
  backend?: string;
  upstream_model?: string;
  [key: string]: unknown;
}

export interface RouteTestHandlers {
  onRoute?: (event: RouteTestEvent) => void;
  onDelta?: (text: string) => void;
  /** Thinking of reasoning models (`reasoning_content` / `reasoning` / `thinking`). */
  onReasoning?: (text: string) => void;
  signal?: AbortSignal;
}

export interface ConnectionTestResult {
  backend_id: number;
  status: BackendStatus;
  latency_ms: number | null;
  detail: string | null;
  discovered_models: string[];
}

export interface WakeResult {
  backend_id: number;
  methods: string[];
  ok: boolean;
  detail: string | null;
}

export interface DiscoveredModel {
  id: string;
  owned_by: string | null;
}

export class ApiError extends Error {
  status: number;
  detail: unknown;
  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

type UnauthorizedHandler = () => void;
let onUnauthorized: UnauthorizedHandler | null = null;

export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  onUnauthorized = handler;
}

function extractMessage(status: number, body: unknown): string {
  if (body && typeof body === "object") {
    const detail = (body as { detail?: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      const parts = detail
        .map((d) => {
          if (d && typeof d === "object" && "msg" in d) {
            const loc = Array.isArray((d as { loc?: unknown[] }).loc) ? (d as { loc: unknown[] }).loc.slice(1).join(".") : "";
            const msg = String((d as { msg: unknown }).msg).replace(/^Value error, /, "");
            return loc ? `${loc}: ${msg}` : msg;
          }
          return String(d);
        })
        .filter(Boolean);
      if (parts.length) return parts.join("; ");
    }
    const error = (body as { error?: { message?: string } }).error;
    if (error?.message) return error.message;
  }
  return `Request failed (${status})`;
}

/** The first-run wizard's endpoints need the setup code RMT prints in its log while no admin account exists. */
export const SETUP_CODE_HEADER = "X-RMT-Setup-Code";

export async function request<T>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<T> {
  const { json, headers, ...rest } = init;
  const response = await fetch(path, {
    credentials: "include",
    ...rest,
    headers: {
      Accept: "application/json",
      ...(json !== undefined ? { "Content-Type": "application/json" } : {}),
      ...(headers ?? {}),
    },
    body: json !== undefined ? JSON.stringify(json) : rest.body,
  });
  if (response.status === 204) return undefined as T;
  const text = await response.text();
  let body: unknown = null;
  if (text) {
    try {
      body = JSON.parse(text);
    } catch {
      body = text;
    }
  }
  if (!response.ok) {
    // A locked kiosk is not a signed-out admin session: its 401s never touch the login state.
    if (response.status === 401 && !path.startsWith("/api/auth/login") && !path.includes("kiosk") && onUnauthorized) onUnauthorized();
    throw new ApiError(response.status, extractMessage(response.status, body), body);
  }
  return body as T;
}

/** Avatars are uploaded as the raw image (the server checks the bytes too): raster formats only, SVG can carry script. */
export const AVATAR_TYPES = ["image/png", "image/jpeg", "image/webp", "image/gif"] as const;
export const AVATAR_MAX_BYTES = 2 * 1024 * 1024;
const AVATAR_PATH = /^\/api\/avatars\/(user|backend)-[0-9a-f]{32}\.(png|jpg|webp|gif)$/;

/** Why a picked file cannot be an avatar, or null when it can. */
export function avatarFileProblem(file: Pick<File, "type" | "size">): string | null {
  if (!(AVATAR_TYPES as readonly string[]).includes(file.type)) return "Choose a PNG, JPEG, WebP or GIF image";
  if (file.size > AVATAR_MAX_BYTES) return `The image is ${(file.size / 1024 / 1024).toFixed(1)} MB; avatars may be at most 2 MB`;
  if (file.size === 0) return "The file is empty";
  return null;
}

/** An avatar URL safe to use as an `<img src>`: only the same-origin paths the server generates, else null. */
export function avatarSrc(url: string | null | undefined): string | null {
  return url && AVATAR_PATH.test(url) ? url : null;
}

function uploadAvatar<T>(path: string, file: Blob): Promise<T> {
  return request<T>(path, { method: "PUT", body: file, headers: { "Content-Type": file.type } });
}

function query(params: Record<string, string | number | boolean | undefined | null>): string {
  const search = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== "" && v !== null) search.set(k, String(v));
  });
  const s = search.toString();
  return s ? `?${s}` : "";
}

/** Split a text/event-stream body into `{ event, data }` records; `rest` is the unfinished tail to carry over. */
export function parseSseBlocks(buffer: string): { events: Array<{ event: string; data: string }>; rest: string } {
  const blocks = buffer.split(/\r?\n\r?\n/);
  const rest = blocks.pop() ?? "";
  const events: Array<{ event: string; data: string }> = [];
  for (const block of blocks) {
    let event = "message";
    const data: string[] = [];
    for (const line of block.split(/\r?\n/)) {
      if (line.startsWith("event:")) event = line.slice(6).trim();
      else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
    }
    if (data.length) events.push({ event, data: data.join("\n") });
  }
  return { events, rest };
}

/**
 * Send one real chat request through the routing engine as the logged-in account and follow it live:
 * `onRoute` gets every engine event, `onDelta` the streamed text, the promise resolves with the final result.
 */
/** `route`: an unsaved canvas draft the request should follow instead of the saved rules (nothing is stored). */
async function runRouteTest(
  input: { model: string; prompt?: string; max_tokens?: number; route?: RouteInput; mode?: TestMode; voice?: string; b64?: boolean },
  handlers: RouteTestHandlers = {},
): Promise<RouteTestResult> {
  const response = await fetch("/api/admin/routes/test", {
    method: "POST",
    credentials: "include",
    headers: { Accept: "text/event-stream", "Content-Type": "application/json" },
    body: JSON.stringify(input),
    signal: handlers.signal,
  });
  return readTestStream(response, handlers);
}

/** Speech to text in the live test: the audio file is uploaded (at most the gateway's MAX_UPLOAD_MB) and transcribed. */
async function runTranscribeTest(input: { model: string; file: Blob; filename?: string; language?: string; route?: RouteInput }, handlers: RouteTestHandlers = {}): Promise<RouteTestResult> {
  const form = new FormData();
  form.append("model", input.model);
  if (input.language) form.append("language", input.language);
  if (input.route) form.append("route", JSON.stringify(input.route));
  form.append("file", input.file, input.filename ?? "audio");
  const response = await fetch("/api/admin/routes/test/transcribe", { method: "POST", credentials: "include", headers: { Accept: "text/event-stream" }, body: form, signal: handlers.signal });
  return readTestStream(response, handlers);
}

async function readTestStream(response: Response, handlers: RouteTestHandlers): Promise<RouteTestResult> {
  if (!response.ok || !response.body) {
    let body: unknown = null;
    try {
      body = JSON.parse(await response.text());
    } catch {
      /* not JSON */
    }
    if (response.status === 401 && onUnauthorized) onUnauthorized();
    throw new ApiError(response.status, extractMessage(response.status, body), body);
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let result: RouteTestResult | null = null;
  const consume = (text: string) => {
    const parsed = parseSseBlocks(text);
    for (const { event, data } of parsed.events) {
      let payload: unknown;
      try {
        payload = JSON.parse(data);
      } catch {
        continue;
      }
      if (event === "route") handlers.onRoute?.(payload as RouteTestEvent);
      else if (event === "delta") handlers.onDelta?.(String((payload as { text?: unknown }).text ?? ""));
      else if (event === "reasoning") handlers.onReasoning?.(String((payload as { text?: unknown }).text ?? ""));
      else if (event === "result") result = payload as RouteTestResult;
    }
    return parsed.rest;
  };
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer = consume(buffer + decoder.decode(value, { stream: true }));
  }
  consume(`${buffer}${decoder.decode()}\n\n`);
  if (!result) throw new ApiError(502, "The test request ended without a result");
  return result;
}

export const api = {
  auth: {
    me: () => request<User>("/api/auth/me"),
    setupStatus: () => request<SetupStatus>("/api/auth/setup-status"),
    login: (username: string, password: string) => request<User>("/api/auth/login", { method: "POST", json: { username, password } }),
    setup: (input: SetupInput, setupCode: string) => request<User>("/api/auth/setup", { method: "POST", json: input, headers: { [SETUP_CODE_HEADER]: setupCode } }),
    testDatabase: (database: DatabaseConfig, setupCode: string) =>
      request<DatabaseTestResult>("/api/auth/setup/test-db", { method: "POST", json: database, headers: { [SETUP_CODE_HEADER]: setupCode } }),
    logout: () => request<{ ok: boolean }>("/api/auth/logout", { method: "POST" }),
    changePassword: (current_password: string, new_password: string) => request<{ ok: boolean }>("/api/auth/password", { method: "PUT", json: { current_password, new_password } }),
    uploadAvatar: (file: Blob) => uploadAvatar<User>("/api/auth/me/avatar", file),
    removeAvatar: () => request<User>("/api/auth/me/avatar", { method: "DELETE" }),
  },
  gateway: {
    get: () => request<GatewaySettings>("/api/admin/gateway"),
    update: (patch: GatewaySettingsPatch) => request<GatewaySettings>("/api/admin/gateway", { method: "PUT", json: patch }),
    /** A new 10-digit kiosk passcode, returned once (only its hash is stored); older kiosk sessions end. */
    kioskPasscode: () => request<{ passcode: string; set_at: string | null }>("/api/admin/gateway/kiosk-passcode", { method: "POST" }),
  },
  kiosk: {
    status: () => request<KioskStatus>("/api/kiosk/status"),
    topology: () => request<KioskTopologyData>("/api/kiosk/topology"),
    /** Unlock this browser as a kiosk with the passcode; any admin session in it ends. */
    login: (passcode: string) => request<{ message: string }>("/api/auth/kiosk-login", { method: "POST", json: { passcode } }),
    /** An admin hands this screen over to the kiosk: their session here ends. */
    logout: () => request<{ message: string }>("/api/auth/kiosk-logout", { method: "POST" }),
  },
  users: {
    list: () => request<UserWithUsage[]>("/api/admin/users"),
    create: (input: UserInput) => request<UserWithUsage>("/api/admin/users", { method: "POST", json: input }),
    update: (id: number, patch: UserPatch) => request<UserWithUsage>(`/api/admin/users/${id}`, { method: "PATCH", json: patch }),
    resetPassword: (id: number, password: string) => request<{ ok: boolean }>(`/api/admin/users/${id}/password`, { method: "POST", json: { password } }),
    remove: (id: number) => request<void>(`/api/admin/users/${id}`, { method: "DELETE" }),
    usage: (id: number) => request<UserUsage>(`/api/admin/users/${id}/usage`),
    uploadAvatar: (id: number, file: Blob) => uploadAvatar<UserWithUsage>(`/api/admin/users/${id}/avatar`, file),
    removeAvatar: (id: number) => request<UserWithUsage>(`/api/admin/users/${id}/avatar`, { method: "DELETE" }),
  },
  backends: {
    list: () => request<Backend[]>("/api/admin/backends"),
    create: (input: BackendInput) => request<Backend>("/api/admin/backends", { method: "POST", json: input }),
    update: (id: number, input: Partial<BackendInput>) => request<Backend>(`/api/admin/backends/${id}`, { method: "PUT", json: input }),
    remove: (id: number) => request<void>(`/api/admin/backends/${id}`, { method: "DELETE" }),
    test: (id: number) => request<ConnectionTestResult>(`/api/admin/backends/${id}/test`, { method: "POST" }),
    testConfig: (input: BackendTestConfig) => request<BackendTestConfigResult>("/api/admin/backends/test-config", { method: "POST", json: input }),
    wake: (id: number) => request<WakeResult>(`/api/admin/backends/${id}/wake`, { method: "POST" }),
    discover: (id: number) => request<{ backend_id: number; models: DiscoveredModel[]; new_models: string[] }>(`/api/admin/backends/${id}/discover`, { method: "POST" }),
    allModels: () => request<string[]>("/api/admin/backends/models/all"),
    /** The capability matrix (read-only; see lib/providers.ts). */
    providers: () => request<ProviderMatrix>("/api/admin/backends/providers"),
    uploadAvatar: (id: number, file: Blob) => uploadAvatar<Backend>(`/api/admin/backends/${id}/avatar`, file),
    removeAvatar: (id: number) => request<Backend>(`/api/admin/backends/${id}/avatar`, { method: "DELETE" }),
  },
  routes: {
    list: () => request<Route[]>("/api/admin/routes"),
    create: (input: RouteInput) => request<Route>("/api/admin/routes", { method: "POST", json: input }),
    update: (id: number, input: RouteInput) => request<Route>(`/api/admin/routes/${id}`, { method: "PUT", json: input }),
    remove: (id: number) => request<void>(`/api/admin/routes/${id}`, { method: "DELETE" }),
    /** Every rule of one model name (the cards of one trigger) in one transaction: no id = create, id = update. */
    saveGroup: (body: RouteGroupInput) => request<RouteGroupResult>("/api/admin/routes/group", { method: "PUT", json: body }),
    test: runRouteTest,
    testTranscribe: runTranscribeTest,
  },
  keys: {
    list: () => request<ApiKey[]>("/api/admin/keys"),
    create: (input: ApiKeyInput) => request<ApiKeyCreated>("/api/admin/keys", { method: "POST", json: input }),
    update: (id: number, patch: ApiKeyPatch) => request<ApiKey>(`/api/admin/keys/${id}`, { method: "PATCH", json: patch }),
    /** Revoke = delete: the key is gone for good (pause a key with update({ is_active: false })). */
    remove: (id: number) => request<void>(`/api/admin/keys/${id}`, { method: "DELETE" }),
  },
  logs: {
    list: (params: Record<string, string | number | boolean | undefined | null>) => request<RequestLogPage>(`/api/admin/logs${query(params)}`),
  },
  emulations: {
    list: () => request<EmulationList>("/api/admin/emulations"),
    update: (kind: EmulationKind, patch: EmulationPatch) => request<Emulation>(`/api/admin/emulations/${kind}`, { method: "PUT", json: patch }),
    /** `acting`: "user:<id>" or "key:<id>". */
    visible: (kind: EmulationKind, acting: string) => {
      const [what, id] = acting.split(":");
      return request<EmulationVisible>(`/api/admin/emulations/${kind}/visible?${what === "user" ? "user_id" : "api_key_id"}=${encodeURIComponent(id)}`);
    },
  },
  stats: () => request<Stats>("/api/admin/stats"),
  version: () => request<VersionInfo>("/api/version"),
};

export function websocketUrl(path = "/api/ws/events"): string {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}${path}`;
}

/** Convert a saved route into the payload shape accepted by create/update. */
export function routeToInput(route: Route): RouteInput {
  return {
    public_model_name: route.public_model_name,
    routing_mode: route.routing_mode,
    primary_backend_id: route.primary_backend_id,
    primary_upstream_model: route.primary_upstream_model,
    fallback_backend_id: route.fallback_backend_id,
    fallback_upstream_model: route.fallback_upstream_model,
    offline_policy: route.offline_policy,
    fallback_wake_primary: route.fallback_wake_primary,
    fallback_wake_if_sleeping: route.fallback_wake_if_sleeping,
    is_enabled: route.is_enabled,
    workspace: route.workspace,
    race_targets: route.race_targets.map((t) => ({ backend_id: t.backend_id, upstream_model_name: t.upstream_model_name, priority_weight: t.priority_weight, wake_if_sleeping: t.wake_if_sleeping, params: t.params ?? null })),
    race_strategy: route.race_strategy ?? "complete",
    timeout_seconds: route.timeout_seconds ?? null,
    balanced_models: route.balanced_models ?? [],
    // masked header values come back with their ref, so the stored values are kept
    primary_params: route.primary_params ?? null,
    fallback_params: route.fallback_params ?? null,
    // only a rule with a scope carries one (left out, the server keeps what is stored)
    ...(route.applies_to?.length ? { applies_to: route.applies_to } : {}),
  };
}

/** Every model a server serves: the ones it reported, then the ones listed by hand that it did not report. */
export function modelNamesOf(backend: Pick<Backend, "discovered_models" | "manual_models"> | undefined): string[] {
  const discovered = backend?.discovered_models ?? [];
  return [...discovered, ...(backend?.manual_models ?? []).filter((m) => !discovered.includes(m))];
}

/** Deduplicated, sorted union of every enabled server's models plus the names of routing rules ("*" excluded). */
export function allKnownModels(backends: Backend[], routes: Route[] = []): string[] {
  const names = new Set<string>();
  for (const b of backends) if (b.is_enabled !== false) for (const m of modelNamesOf(b)) names.add(m);
  for (const r of routes) {
    // a load balancer's name is only a label: it serves the models it lists
    if (r.routing_mode === "BALANCER") for (const m of r.balanced_models ?? []) names.add(m);
    else if (r.public_model_name !== ACL_ALL) names.add(r.public_model_name);
  }
  return [...names].sort((a, b) => a.localeCompare(b));
}

/**
 * Strict mode (Smart Auto-Routing deleted): the models the servers serve that no enabled rule names, i.e. the ones a
 * client gets a 404 for. None while an enabled `*` rule catches every model.
 */
export function unroutedModels(backends: Backend[], routes: Route[]): string[] {
  const enabled = routes.filter((r) => r.is_enabled);
  if (enabled.some((r) => r.public_model_name === ACL_ALL)) return [];
  const named = new Set(enabled.map((r) => r.public_model_name));
  return allKnownModels(backends).filter((m) => !named.has(m));
}

/** Base URL of the OpenAI-compatible API on the port the UI is served from (admin port). */
export function gatewayBaseUrl(path = "/v1", origin: string = window.location.origin): string {
  return `${origin.replace(/\/$/, "")}${path}`;
}

export interface EndpointUrls {
  /** Dedicated inference API URL (http://<host>:8000/v1 or the admin-configured public base URL). */
  apiUrl: string | null;
  /** Whether the dedicated inference URL uses HTTPS. */
  apiTls: boolean;
  /** /v1 on the admin (UI) port, when enabled. */
  adminUrl: string | null;
  adminTls: boolean;
  /** Optional alias path (/api/<slug>/v1) on the API port, when a slug is configured. */
  aliasUrl: string | null;
  /** The URL clients should use by default. */
  primaryUrl: string;
  primaryTls: boolean;
}

/**
 * Where clients should point. Never hardcodes 127.0.0.1: without an admin override, the host is taken from the
 * browser's location so that a UI opened via a LAN IP advertises that same IP.
 */
export function endpointUrls(settings: GatewaySettings | null, loc: { protocol: string; hostname: string; origin: string } = window.location): EndpointUrls {
  const adminTls = loc.protocol === "https:";
  // Without a dedicated inference listener the admin port always serves /v1 (the backend ignores the switch then).
  const dedicated = Boolean(settings?.api_enabled && settings.api_port);
  const adminUrl = settings === null || settings.allow_v1_on_admin_port || !dedicated ? gatewayBaseUrl("/v1", loc.origin) : null;
  let apiUrl: string | null = null;
  let apiTls = false;
  if (settings?.public_base_url) {
    apiUrl = `${settings.public_base_url.replace(/\/$/, "")}/v1`;
    apiTls = settings.public_base_url.startsWith("https://");
  } else if (settings?.api_enabled && settings.api_port) {
    apiTls = settings.api_tls;
    const host = loc.hostname.includes(":") ? `[${loc.hostname}]` : loc.hostname;
    apiUrl = `${apiTls ? "https" : "http"}://${host}:${settings.api_port}/v1`;
  }
  const base = apiUrl ?? adminUrl ?? gatewayBaseUrl("/v1", loc.origin);
  const aliasUrl = settings?.endpoint_slug ? base.replace(/\/v1$/, `/api/${settings.endpoint_slug}/v1`) : null;
  const primaryTls = apiUrl ? apiTls : adminTls;
  return { apiUrl, apiTls, adminUrl, adminTls, aliasUrl, primaryUrl: base, primaryTls };
}

/** Human-facing state for a backend: WoL-enabled servers that are offline are "sleeping", not broken. */
export type DisplayState = "online" | "degraded" | "waking" | "sleeping" | "offline";
export function displayState(status: BackendStatus, wolEnabled: boolean): DisplayState {
  if (status === "ONLINE") return "online";
  if (status === "DEGRADED") return "degraded";
  if (status === "WAKING") return "waking";
  return wolEnabled ? "sleeping" : "offline";
}

/** Permission helpers shared by pages and the navbar. */
export const isAdmin = (user: User | null | undefined): boolean => user?.role === "admin";
export const canManageRoutes = (user: User | null | undefined): boolean => isAdmin(user) || Boolean(user?.can_manage_routes);
export const canManageBackends = (user: User | null | undefined): boolean => isAdmin(user) || Boolean(user?.can_manage_backends);
export const canCreateKeys = (user: User | null | undefined): boolean => isAdmin(user) || Boolean(user?.can_create_keys);
export const ACCESS_DENIED = "Contact admin to request access";

/** Quick presets for API key expiry. */
export const EXPIRY_PRESETS: Array<{ label: string; hours: number | null }> = [
  { label: "Never", hours: null },
  { label: "24h", hours: 24 },
  { label: "7d", hours: 24 * 7 },
  { label: "30d", hours: 24 * 30 },
  { label: "90d", hours: 24 * 90 },
];

export function expiryFromPreset(hours: number | null, now: Date = new Date()): string | null {
  if (hours === null) return null;
  return new Date(now.getTime() + hours * 3600_000).toISOString();
}
