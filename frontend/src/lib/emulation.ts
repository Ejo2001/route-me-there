/** Settings → Emulate other providers: the card's draft, its problems, what it exposes (pure, unit-tested). */
import type { ApiKey, Emulation, EmulationKind, EmulationPatch, EmulationStatus, EmulationVisible, UserWithUsage, WyomingOptions } from "@/lib/api";

export interface EmulationProblem {
  field: string;
  message: string;
}

/** The editable state of one card; numbers stay strings while typed. */
export interface EmulationDraft {
  enabled: boolean;
  bind_host: string;
  port: string;
  allow: string;
  auth_mode: "none" | "api_key";
  /** "" (nobody), "user:<id>" or "key:<id>". */
  acting: string;
  options: Record<string, unknown>;
}

export function actingValue(card: Pick<Emulation, "acting_kind" | "acting_user_id" | "acting_api_key_id">): string {
  if (card.acting_kind === "user" && card.acting_user_id != null) return `user:${card.acting_user_id}`;
  if (card.acting_kind === "key" && card.acting_api_key_id != null) return `key:${card.acting_api_key_id}`;
  return "";
}

export function draftOf(card: Emulation): EmulationDraft {
  return {
    enabled: card.enabled,
    bind_host: card.bind_host,
    port: String(card.port),
    allow: card.allow_cidrs.join("\n"),
    auth_mode: card.auth_mode,
    acting: actingValue(card),
    options: { ...card.options },
  };
}

/** The allow-list as typed: one address or network per line (commas and spaces work too). */
export function parseCidrs(text: string): string[] {
  return text.split(/[\s,;]+/).map((s) => s.trim()).filter(Boolean);
}

const IPV4 = /^(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}$/;
const IPV6 = /^[0-9a-f:]+(:(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3})?$/i;

export function isIpAddress(value: string): boolean {
  return IPV4.test(value) || (value.includes(":") && IPV6.test(value));
}

/** Why an allow-list entry is not an address or network ("" when it is). */
export function cidrProblem(value: string): string {
  const [address, prefix, extra] = value.split("/");
  if (extra !== undefined || !isIpAddress(address)) return `'${value}' is not an IP address or network (e.g. 192.168.1.0/24, 10.0.0.5)`;
  if (prefix === undefined) return "";
  const max = address.includes(":") ? 128 : 32;
  if (!/^\d+$/.test(prefix) || Number(prefix) > max) return `'${value}' has an invalid prefix length (0 to ${max})`;
  return "";
}

function ipv4Value(text: string): bigint | null {
  if (!IPV4.test(text)) return null;
  return text.split(".").reduce((value, part) => (value << 8n) | BigInt(Number(part)), 0n);
}

function ipv6Value(text: string): bigint | null {
  let head = text;
  const last = text.slice(text.lastIndexOf(":") + 1);
  if (last.includes(".")) {
    const v4 = ipv4Value(last);
    if (v4 === null) return null;
    head = `${text.slice(0, text.lastIndexOf(":") + 1)}${(v4 >> 16n).toString(16)}:${(v4 & 0xffffn).toString(16)}`;
  }
  const halves = head.split("::");
  if (halves.length > 2) return null;
  const left = halves[0] ? halves[0].split(":") : [];
  const right = halves.length === 2 && halves[1] ? halves[1].split(":") : [];
  const missing = 8 - left.length - right.length;
  if (halves.length === 1 ? missing !== 0 : missing < 1) return null;
  let value = 0n;
  for (const group of [...left, ...Array<string>(halves.length === 2 ? missing : 0).fill("0"), ...right]) {
    if (!/^[0-9a-f]{1,4}$/i.test(group)) return null;
    value = (value << 16n) | BigInt(parseInt(group, 16));
  }
  return value;
}

const MAPPED = 0xffffn << 32n; // ::ffff:0:0/96, IPv4 addresses on a dual-stack socket

/** An allow-list entry as the range of addresses it admits ([family, first, last]); IPv4-mapped IPv6 networks count as
 * the IPv4 networks they are, host bits are ignored (the server stores 10.0.0.0/8 for 10.0.0.1/8). */
function cidrRange(value: string): [4 | 6, bigint, bigint] | null {
  const [address, prefix] = value.split("/");
  let family: 4 | 6 = address.includes(":") ? 6 : 4;
  let ip = family === 4 ? ipv4Value(address) : ipv6Value(address);
  let length = prefix === undefined ? (family === 4 ? 32 : 128) : Number(prefix);
  if (ip === null || !Number.isInteger(length)) return null;
  if (family === 6 && length >= 96 && ip >> 32n === 0xffffn) {
    family = 4;
    ip -= MAPPED;
    length -= 96;
  }
  const size = 1n << BigInt((family === 4 ? 32 : 128) - length);
  const first = ip - (ip % size);
  return [family, first, first + size - 1n];
}

/** The IP version whose every address the allow-list admits as a whole, or null: 0.0.0.0/1 plus 128.0.0.0/1 is
 * 0.0.0.0/0. The same cases as the server's `covers_everyone` (backend/tests/data/allow_list_everyone.json). */
export function coversEveryone(cidrs: string[]): 4 | 6 | null {
  const ranges = cidrs.map(cidrRange).filter((r): r is [4 | 6, bigint, bigint] => r !== null);
  for (const family of [4, 6] as const) {
    const top = (1n << BigInt(family === 4 ? 32 : 128)) - 1n;
    let next = 0n; // the first address not admitted yet
    for (const [, first, last] of ranges.filter((r) => r[0] === family).sort((a, b) => (a[1] < b[1] ? -1 : a[1] > b[1] ? 1 : 0))) {
      if (first > next) break;
      if (last + 1n > next) next = last + 1n;
    }
    if (next > top) return family;
  }
  return null;
}

export function emulationProblems(draft: EmulationDraft, card: Emulation, reservedPorts: number[] = []): EmulationProblem[] {
  const problems: EmulationProblem[] = [];
  const port = Number(draft.port);
  if (!/^\d+$/.test(draft.port.trim()) || port < 1 || port > 65535) problems.push({ field: "port", message: "The port must be a number from 1 to 65535" });
  else if (reservedPorts.includes(port)) problems.push({ field: "port", message: `Port ${port} is one of RMT's own listeners` });
  if (!isIpAddress(draft.bind_host.trim())) problems.push({ field: "bind_host", message: "The bind address must be an IP address (0.0.0.0 = every IPv4 interface, :: = every interface)" });
  const cidrs = parseCidrs(draft.allow);
  const bad = cidrs.map(cidrProblem).find(Boolean);
  if (bad) problems.push({ field: "allow_cidrs", message: bad });
  else if (draft.auth_mode === "none" && coversEveryone(cidrs) !== null) {
    problems.push({ field: "allow_cidrs", message: `Together these entries admit every IPv${coversEveryone(cidrs)} address: without authentication the allow-list must restrict who can connect` });
  }
  if (!card.auth_modes.includes(draft.auth_mode)) problems.push({ field: "auth_mode", message: "The Wyoming protocol has no authentication: the allow-list decides who may connect" });
  if (draft.enabled && draft.auth_mode === "none") {
    if (!cidrs.length) problems.push({ field: "allow_cidrs", message: "Without authentication an allow-list is required: add the addresses that may connect (e.g. your Home Assistant's)" });
    if (!draft.acting) problems.push({ field: "acting", message: "Without authentication requests run as a user or an API key: choose who" });
  }
  return problems;
}

/** The save: everything the card holds (the server keeps what is left out, so a partial save works too). */
export function patchOf(draft: EmulationDraft): EmulationPatch {
  const [kind, id] = draft.acting.split(":");
  return {
    enabled: draft.enabled,
    bind_host: draft.bind_host.trim(),
    port: Number(draft.port),
    allow_cidrs: parseCidrs(draft.allow),
    auth_mode: draft.auth_mode,
    acting_kind: kind === "user" || kind === "key" ? kind : null,
    acting_user_id: kind === "user" ? Number(id) : null,
    acting_api_key_id: kind === "key" ? Number(id) : null,
    options: draft.options,
  };
}

function where(bindHost: string, port: number): string {
  if (bindHost === "0.0.0.0") return `port ${port} of every IPv4 interface`;
  if (bindHost === "::") return `port ${port} of every interface`;
  if (bindHost === "127.0.0.1" || bindHost === "::1") return `port ${port} of this host only (${bindHost})`;
  return `${bindHost}:${port}`;
}

export const ADMIN_USER_WARNING = "That account is an admin: no model access list and no quota limits it.";
export const ADMIN_KEY_WARNING = "That key belongs to an admin: no user quota limits it, only the key's own limits.";

/** Why the identity being chosen (the draft's "user:<id>" / "key:<id>") is not limited like an ordinary account, or
 * null: an admin user, or a key an admin owns (a key without an owner predates accounts and is an admin's). */
export function actingWarning(acting: string, users: Pick<UserWithUsage, "id" | "role">[], keys: Pick<ApiKey, "id" | "user_id">[]): string | null {
  const [kind, value] = acting.split(":");
  const id = Number(value);
  if (kind === "user") return users.find((u) => u.id === id)?.role === "admin" ? ADMIN_USER_WARNING : null;
  if (kind !== "key") return null;
  const key = keys.find((k) => k.id === id);
  if (!key) return null;
  return key.user_id == null || users.find((u) => u.id === key.user_id)?.role === "admin" ? ADMIN_KEY_WARNING : null;
}

/** What the card exposes, in plain sentences (the "effective exposure" box). `warning`: actingWarning of the draft. */
export function exposureLines(draft: EmulationDraft, card: Emulation, actingLabel: string | null, warning: string | null = null): string[] {
  const port = Number(draft.port) || card.port;
  const cidrs = parseCidrs(draft.allow);
  const lines: string[] = [];
  if (!draft.enabled) return [`Off: RMT does not listen on port ${port}.`];
  const from = cidrs.length ? `from ${cidrs.join(", ")}` : "from any address";
  if (draft.auth_mode === "api_key") {
    lines.push(`Any client ${from} with an RMT API key can use ${where(draft.bind_host, port)}; the key's own model access, quotas and logging apply.`);
    if (!cidrs.length) {
      lines.push(
        "With an empty allow-list anyone who can reach this port can open connections and try keys. Requests without a valid key are refused before their body is read, and connections are capped per address and in total; list your clients' addresses when you can.",
      );
    }
  } else {
    const who = actingLabel ?? "the chosen user or key";
    lines.push(`Anyone ${from} can use ${where(draft.bind_host, port)} without a key, as ${who}: its model access, quotas and logging apply.`);
  }
  if (warning && draft.auth_mode === "none") lines.push(warning);
  lines.push(`Docker: the port is reachable only if it is published (ports: "${port}:${port}"); with network_mode: host (the default compose file) it is reachable at once.`);
  if (cidrs.length) {
    lines.push(
      "Ports published through Docker's userland proxy, or by rootless Docker, can make every client appear as the bridge gateway (e.g. 172.17.0.1), so the allow-list sees that address. If Home Assistant is refused although its address is listed, Last rejected below shows the address RMT saw. Allowing the gateway admits everyone who can reach the published port: use host networking (unaffected) or an API key instead.",
    );
  }
  return lines;
}

/** Whether the allow-list being edited (as typed) already admits `ip`: an empty list admits everyone with a key. */
export function allowListAdmits(allow: string, authMode: EmulationDraft["auth_mode"], ip: string): boolean {
  const cidrs = parseCidrs(allow);
  if (!cidrs.length) return authMode === "api_key";
  const address = cidrRange(ip);
  if (address === null) return false;
  return cidrs.map(cidrRange).some((range) => range !== null && range[0] === address[0] && range[1] <= address[1] && address[1] <= range[2]);
}

/** The allow-list as typed, with `ip` on a line of its own at the end. */
export function withAllowed(allow: string, ip: string): string {
  const kept = allow.trimEnd();
  return kept.trim() ? `${kept}\n${ip}` : ip;
}

/** Whether an address looks like a Docker bridge gateway (172.16.0.0/12 ending in .1) or Docker Desktop's VM network
 * (192.168.65.0/24): every client of a port published through Docker's proxy can arrive from it. */
export function isDockerGateway(ip: string): boolean {
  const range = isIpAddress(ip) ? cidrRange(ip) : null;
  if (range === null || range[0] !== 4) return false;
  const v4 = range[1];
  return (v4 >> 20n === 0xac1n && (v4 & 0xffn) === 1n) || v4 >> 8n === 0xc0a841n;
}

/** Shown instead of RMT's address when the browser's would mean Home Assistant's own machine. */
export const LAN_ADDRESS_PLACEHOLDER = "<this machine's LAN address>";

/** Whether a host (as `location.hostname` gives it, IPv6 in brackets) only ever means the machine it is used on:
 * localhost and *.localhost, 127.0.0.0/8, ::1 (also IPv4-mapped), and the wildcard addresses. */
export function isLoopbackHost(host: string): boolean {
  const name = host.trim().toLowerCase().replace(/^\[(.*)\]$/, "$1").replace(/\.$/, "");
  if (name === "localhost" || name.endsWith(".localhost")) return true;
  const v4 = ipv4Value(name);
  if (v4 !== null) return v4 >> 24n === 127n || v4 === 0n;
  const v6 = name.includes(":") ? ipv6Value(name) : null;
  if (v6 === null) return false;
  return v6 === 0n || v6 === 1n || (v6 >> 32n === 0xffffn && (v6 & 0xffffffffn) >> 24n === 127n);
}

function hostFor(draft: Pick<EmulationDraft, "bind_host">, browserHost: string): string | null {
  if (draft.bind_host !== "0.0.0.0" && draft.bind_host !== "::") return draft.bind_host;
  return isLoopbackHost(browserHost) ? null : browserHost.replace(/^\[(.*)\]$/, "$1");
}

/** What to enter in Home Assistant (or another client). A listener on every interface is reached at the address the
 * browser used, unless that is a loopback one (localhost means Home Assistant's own machine to Home Assistant). */
export function clientAddress(card: Pick<Emulation, "kind">, draft: Pick<EmulationDraft, "bind_host" | "port">, browserHost: string): string {
  const host = hostFor(draft, browserHost) ?? LAN_ADDRESS_PLACEHOLDER;
  const shown = host.includes(":") ? `[${host}]` : host;
  return card.kind === "ollama" ? `http://${shown}:${draft.port}` : `Host ${host}, port ${draft.port}`;
}

/** Why clientAddress shows a placeholder, or null when it shows a real address. */
export function clientAddressHint(draft: Pick<EmulationDraft, "bind_host">, browserHost: string): string | null {
  if (hostFor(draft, browserHost) !== null) return null;
  return "This page is open on a loopback address, which to Home Assistant means its own machine: use the LAN address of the machine RMT runs on (e.g. 192.168.1.10).";
}

export interface VisibleGroup {
  title: string;
  names: string[];
}

const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/** The card's preview of what a client is offered (Ollama: chat models; Wyoming: speech to text models and voices):
 * lists of names (shown folded) and warnings for what is missing. */
export function visibleLines(kind: EmulationKind, visible: EmulationVisible): { groups: VisibleGroup[]; warnings: string[] } {
  const groups: VisibleGroup[] = [];
  const warnings: string[] = [];
  if (kind === "ollama") {
    const chat = visible.models?.chat ?? [];
    if (chat.length) groups.push({ title: `${count(chat.length, "chat model", "chat models")} visible to Home Assistant`, names: chat });
    else {
      warnings.push(
        `No chat model is visible to Home Assistant as ${visible.identity}: it will show only its own suggested models, and picking one fails with “Model downloading failed”. Check its Allowed models, and that a server or rule offers chat.`,
      );
    }
  } else {
    // Home Assistant creates a speech to text / text to speech entity only for a kind describe lists.
    const stt = visible.models?.stt ?? [];
    const tts = visible.models?.tts ?? [];
    if (stt.length) groups.push({ title: `${count(stt.length, "speech to text model", "speech to text models")} advertised to Home Assistant`, names: stt });
    if (tts.length) groups.push({ title: `${count(tts.length, "text to speech voice", "text to speech voices")} advertised to Home Assistant`, names: tts });
    const as = `advertised to Home Assistant as ${visible.identity}`;
    if (!stt.length && !tts.length) {
      warnings.push(`Nothing is ${as}: Home Assistant will find no services and add nothing. Check its Allowed models, and that a server offers speech to text or text to speech.`);
    } else if (!stt.length) {
      warnings.push(`No speech to text model is ${as}: it will create only a text to speech entity, no speech to text entity.`);
    } else if (!tts.length) {
      warnings.push(`No text to speech voice is ${as}: it will create only a speech to text entity, no text to speech entity.`);
    }
  }
  return { groups, warnings };
}

export type StatusTone = "off" | "ok" | "warn" | "error";

/** One line for the card's badge: this replica's state, or how many replicas listen. */
export function statusSummary(statuses: EmulationStatus[]): { tone: StatusTone; text: string } {
  const [mine] = statuses;
  if (!mine) return { tone: "off", text: "Off" };
  const listening = statuses.filter((s) => s.state === "listening").length;
  if (statuses.length > 1 && statuses.some((s) => s.state !== "off")) {
    const tone: StatusTone = listening === statuses.length ? "ok" : listening ? "warn" : "error";
    return { tone, text: `Listening on ${listening} of ${statuses.length} replicas` };
  }
  if (mine.state === "listening") return { tone: "ok", text: `Listening on ${mine.address}:${mine.port}` };
  if (mine.state === "error") return { tone: "error", text: mine.error ?? "Error" };
  if (mine.state === "stopping") return { tone: "warn", text: "Stopping" };
  return { tone: "off", text: "Off" };
}

/** "voice: speaker, speaker" lines <-> the voice_speakers option. */
export function formatVoiceSpeakers(map: Record<string, string[]>): string {
  return Object.entries(map)
    .map(([voice, speakers]) => `${voice}: ${speakers.join(", ")}`)
    .join("\n");
}

export function parseVoiceSpeakers(text: string): Record<string, string[]> {
  const out: Record<string, string[]> = {};
  for (const line of text.split("\n")) {
    const at = line.indexOf(":");
    if (at < 0) continue;
    const voice = line.slice(0, at).trim();
    const speakers = line.slice(at + 1).split(",").map((s) => s.trim()).filter(Boolean);
    if (voice && speakers.length) out[voice] = speakers;
  }
  return out;
}

/** Voices whose speakers list leaves out the default speaker (a request without a speaker gets one it lacks). */
export function speakerWarnings(options: Pick<WyomingOptions, "voice_speakers" | "default_speaker">): string[] {
  if (!options.default_speaker) return [];
  return Object.entries(options.voice_speakers)
    .filter(([, speakers]) => !speakers.includes(options.default_speaker))
    .map(([voice]) => `The default speaker '${options.default_speaker}' is not one of ${voice}'s speakers.`);
}

/** The log badge of a request's source. */
export const SOURCE_LABELS: Record<string, string> = { ollama: "via Ollama", wyoming: "via Wyoming" };

export function sourceLabel(source: string | null | undefined): string | null {
  return source ? (SOURCE_LABELS[source] ?? `via ${source}`) : null;
}
