import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import {
  ADMIN_KEY_WARNING,
  ADMIN_USER_WARNING,
  actingWarning,
  allowListAdmits,
  cidrProblem,
  clientAddress,
  clientAddressHint,
  coversEveryone,
  isDockerGateway,
  isLoopbackHost,
  LAN_ADDRESS_PLACEHOLDER,
  draftOf,
  emulationProblems,
  exposureLines,
  formatVoiceSpeakers,
  parseCidrs,
  parseVoiceSpeakers,
  patchOf,
  sourceLabel,
  speakerWarnings,
  statusSummary,
  visibleLines,
  withAllowed,
} from "@/lib/emulation";
import { card, off } from "@/test/emulation-helpers";

describe("emulation helpers", () => {
  it("reads an allow-list as typed and explains a bad entry", () => {
    expect(parseCidrs("192.168.1.20\n10.0.0.0/24, ::1  fd00::/8")).toEqual(["192.168.1.20", "10.0.0.0/24", "::1", "fd00::/8"]);
    expect(cidrProblem("192.168.1.0/24")).toBe("");
    expect(cidrProblem("fd00::/8")).toBe("");
    expect(cidrProblem("::ffff:10.0.0.5")).toBe("");
    expect(cidrProblem("homeassistant.local")).toMatch(/not an IP address/);
    expect(cidrProblem("10.0.0.0/33")).toMatch(/prefix length \(0 to 32\)/);
    expect(cidrProblem("300.1.1.1")).toMatch(/not an IP address/);
  });

  it("lists every reason a card cannot be saved, like the server", () => {
    const ollama = card();
    const ok = draftOf(ollama);
    expect(emulationProblems(ok, ollama, [8443, 8000])).toEqual([]);
    const fields = (draft: ReturnType<typeof draftOf>, c = ollama) => emulationProblems(draft, c, [8443, 8000]).map((p) => p.field);
    expect(fields({ ...ok, port: "8000" })).toEqual(["port"]);
    expect(fields({ ...ok, port: "99999" })).toEqual(["port"]);
    expect(fields({ ...ok, bind_host: "localhost" })).toEqual(["bind_host"]);
    expect(fields({ ...ok, enabled: true, auth_mode: "none" })).toEqual(["allow_cidrs", "acting"]);
    expect(fields({ ...ok, enabled: true, auth_mode: "none", allow: "0.0.0.0/0", acting: "user:2" })).toEqual(["allow_cidrs"]);
    expect(fields({ ...ok, enabled: true, auth_mode: "none", allow: "192.168.1.5", acting: "user:2" })).toEqual([]);
    expect(fields({ ...ok, enabled: true })).toEqual([]); // with an API key: no list needed
    const wyoming = card({ kind: "wyoming", auth_modes: ["none"], auth_mode: "none" });
    expect(fields({ ...draftOf(wyoming), auth_mode: "api_key" }, wyoming)).toEqual(["auth_mode"]);
  });

  it("refuses, without a key, an allow-list that as a whole admits everyone (the cases the backend checks too)", () => {
    const file = path.resolve(__dirname, "../../../backend/tests/data/allow_list_everyone.json");
    const { cases } = JSON.parse(readFileSync(file, "utf8")) as { cases: { cidrs: string[]; everyone: boolean }[] };
    expect(cases.length).toBeGreaterThan(10);
    const c = card();
    for (const { cidrs, everyone } of cases) {
      expect(coversEveryone(cidrs) !== null, cidrs.join(" + ")).toBe(everyone);
      const draft = { ...draftOf(c), enabled: true, auth_mode: "none" as const, allow: cidrs.join("\n") || "10.0.0.5", acting: "user:2" };
      expect(emulationProblems(draft, c).some((p) => p.field === "allow_cidrs"), cidrs.join(" + ")).toBe(everyone);
    }
  });

  it("saves what the card holds", () => {
    const draft = { ...draftOf(card()), enabled: true, port: "11500", allow: "10.0.0.5\n10.0.0.6", auth_mode: "none" as const, acting: "key:7" };
    expect(patchOf(draft)).toEqual({
      enabled: true, bind_host: "0.0.0.0", port: 11500, allow_cidrs: ["10.0.0.5", "10.0.0.6"], auth_mode: "none", acting_kind: "key", acting_user_id: null,
      acting_api_key_id: 7, options: { v: 1, max_connections: 32, max_connections_per_address: 8, max_body_mb: 20 },
    });
    expect(patchOf({ ...draft, acting: "" }).acting_kind).toBeNull();
  });

  it("says plainly who can reach what, and how Docker and its proxy change that", () => {
    const c = card();
    expect(exposureLines(draftOf(c), c, null)).toEqual(["Off: RMT does not listen on port 11434."]);
    const open = exposureLines({ ...draftOf(c), enabled: true, auth_mode: "none", allow: "192.168.1.0/24", acting: "user:2" }, c, "user 'homeassistant'");
    expect(open[0]).toBe("Anyone from 192.168.1.0/24 can use port 11434 of every IPv4 interface without a key, as user 'homeassistant': its model access, quotas and logging apply.");
    expect(open.some((l) => l.startsWith("Docker: the port is reachable only if it is published") && l.includes("network_mode: host"))).toBe(true);
    expect(open.some((l) => l.includes("bridge gateway") && l.includes("Last rejected") && l.includes("use host networking"))).toBe(true);
    const keyed = exposureLines({ ...draftOf(c), enabled: true, bind_host: "127.0.0.1" }, c, null);
    expect(keyed[0]).toBe("Any client from any address with an RMT API key can use port 11434 of this host only (127.0.0.1); the key's own model access, quotas and logging apply.");
    expect(keyed.some((l) => l.includes("bridge gateway"))).toBe(false); // no list, nothing it could misread
    // a specific IPv6 bind address is bracketed next to its port
    expect(exposureLines({ ...draftOf(c), enabled: true, bind_host: "fd00::5" }, c, null)[0]).toContain("can use [fd00::5]:11434;");
    expect(exposureLines({ ...draftOf(c), enabled: true, bind_host: "192.168.1.10" }, c, null)[0]).toContain("can use 192.168.1.10:11434;");
    // an empty list in API-key mode is not hidden behind "a key is still needed": anyone can connect and try keys
    expect(keyed[1]).toBe(
      "With an empty allow-list anyone who can reach this port can open connections and try keys. Requests without a valid key are refused before their body is read, and connections are capped per address and in total; list your clients' addresses when you can.",
    );
    expect(exposureLines({ ...draftOf(c), enabled: true, allow: "10.0.0.5" }, c, null).some((l) => l.includes("try keys"))).toBe(false);
    const admin = card({ acting_unrestricted: true });
    const asAdmin = { ...draftOf(admin), enabled: true, auth_mode: "none" as const, allow: "10.0.0.5", acting: "user:1" };
    expect(exposureLines(asAdmin, admin, "user 'admin'", ADMIN_USER_WARNING)).toContain("That account is an admin: no model access list and no quota limits it.");
    // the saved card's flag is not what the box shows: only the warning for the choice being made
    expect(exposureLines({ ...asAdmin, acting: "user:2" }, admin, "user 'homeassistant'", null).some((l) => l.includes("admin"))).toBe(false);
  });

  it("warns about the identity being chosen: an admin, or a key an admin owns", () => {
    const users = [{ id: 1, role: "admin" as const }, { id: 2, role: "user" as const }];
    const keys = [{ id: 7, user_id: 2 }, { id: 8, user_id: 1 }, { id: 9, user_id: null }];
    expect(actingWarning("user:1", users, keys)).toBe(ADMIN_USER_WARNING);
    expect(actingWarning("user:2", users, keys)).toBeNull();
    expect(actingWarning("key:7", users, keys)).toBeNull();
    expect(actingWarning("key:8", users, keys)).toBe(ADMIN_KEY_WARNING);
    expect(actingWarning("key:9", users, keys)).toBe(ADMIN_KEY_WARNING); // a key from before accounts is an admin's
    expect(actingWarning("", users, keys)).toBeNull();
    expect(ADMIN_KEY_WARNING).toBe("That key belongs to an admin: no user quota limits it, only the key's own limits.");
  });

  it("tells what to enter in Home Assistant", () => {
    expect(clientAddress({ kind: "ollama" }, { bind_host: "0.0.0.0", port: "11434" }, "rmt.lan")).toBe("http://rmt.lan:11434");
    expect(clientAddress({ kind: "ollama" }, { bind_host: "10.0.0.2", port: "11500" }, "rmt.lan")).toBe("http://10.0.0.2:11500");
    expect(clientAddress({ kind: "wyoming" }, { bind_host: "::", port: "10300" }, "rmt.lan")).toBe("Host rmt.lan, port 10300");
    // a browser gives an IPv6 host in brackets: one pair in a URL, none in Wyoming's Host field
    expect(clientAddress({ kind: "ollama" }, { bind_host: "::", port: "11434" }, "[2001:db8::5]")).toBe("http://[2001:db8::5]:11434");
    expect(clientAddress({ kind: "wyoming" }, { bind_host: "::", port: "10300" }, "[2001:db8::5]")).toBe("Host 2001:db8::5, port 10300");
    expect(clientAddressHint({ bind_host: "0.0.0.0" }, "rmt.lan")).toBeNull();
  });

  it("never tells Home Assistant to reach RMT at localhost", () => {
    for (const loopback of ["localhost", "LOCALHOST", "rmt.localhost", "127.0.0.1", "127.1.2.3", "[::1]", "::1", "[::ffff:127.0.0.1]", "0.0.0.0", "[::]"]) {
      expect(isLoopbackHost(loopback), loopback).toBe(true);
      expect(clientAddress({ kind: "wyoming" }, { bind_host: "0.0.0.0", port: "10300" }, loopback)).toBe(`Host ${LAN_ADDRESS_PLACEHOLDER}, port 10300`);
      expect(clientAddress({ kind: "ollama" }, { bind_host: "::", port: "11434" }, loopback)).toBe(`http://${LAN_ADDRESS_PLACEHOLDER}:11434`);
      expect(clientAddressHint({ bind_host: "0.0.0.0" }, loopback)).toMatch(/LAN address/);
    }
    expect(LAN_ADDRESS_PLACEHOLDER).toBe("<this machine's LAN address>");
    for (const remote of ["rmt.lan", "192.168.1.10", "128.0.0.1", "[2001:db8::1]", "localhost.example.com", "my-localhost"]) {
      expect(isLoopbackHost(remote), remote).toBe(false);
    }
    // a listener bound to one address is reached at that address, whatever the browser used
    expect(clientAddress({ kind: "ollama" }, { bind_host: "192.168.1.10", port: "11434" }, "localhost")).toBe("http://192.168.1.10:11434");
    expect(clientAddressHint({ bind_host: "192.168.1.10" }, "localhost")).toBeNull();
  });

  it("knows a Docker bridge gateway and whether the allow-list already admits an address", () => {
    for (const gateway of ["172.17.0.1", "172.18.0.1", "172.31.255.1", "172.16.0.1", "192.168.65.1", "192.168.65.254", "::ffff:172.17.0.1"]) {
      expect(isDockerGateway(gateway), gateway).toBe(true);
    }
    for (const other of ["172.17.0.2", "172.15.0.1", "172.32.0.1", "192.168.1.1", "192.168.64.1", "192.168.66.1", "10.0.0.1", "fe80::1", "unknown"]) {
      expect(isDockerGateway(other), other).toBe(false);
    }
    expect(allowListAdmits("192.168.1.0/24\n10.0.0.5", "none", "192.168.1.30")).toBe(true);
    expect(allowListAdmits("192.168.1.0/24", "none", "172.17.0.1")).toBe(false);
    expect(allowListAdmits("::ffff:172.17.0.0/112", "none", "172.17.0.1")).toBe(true);
    expect(allowListAdmits("fe80::/64", "none", "fe80::1")).toBe(true);
    expect(allowListAdmits("", "api_key", "172.17.0.1")).toBe(true); // an empty list with a key admits everyone
    expect(allowListAdmits("", "none", "172.17.0.1")).toBe(false);
    expect(withAllowed("192.168.1.20\n", "172.17.0.1")).toBe("192.168.1.20\n172.17.0.1");
    expect(withAllowed("192.168.1.20, 10.0.0.5", "172.17.0.1")).toBe("192.168.1.20, 10.0.0.5\n172.17.0.1");
    expect(withAllowed("  ", "172.17.0.1")).toBe("172.17.0.1");
  });

  it("sums up what Home Assistant will be offered", () => {
    expect(visibleLines("ollama", { identity: "the API key 'HA'", refused: null, models: { chat: ["llama3:latest"] } })).toEqual({
      groups: [{ title: "1 chat model visible to Home Assistant", names: ["llama3:latest"] }], warnings: [],
    });
    const none = visibleLines("ollama", { identity: "the API key 'HA'", refused: null, models: { chat: [] } });
    expect(none.groups).toEqual([]);
    expect(none.warnings).toEqual([
      "No chat model is visible to Home Assistant as the API key 'HA': it will show only its own suggested models, and picking one fails with “Model downloading failed”. Check its Allowed models, and that a server or rule offers chat.",
    ]);
    expect(visibleLines("ollama", { identity: "x", refused: null, models: {} }).warnings).toHaveLength(1); // nothing sent is nothing visible
  });

  it("sums up what Wyoming advertises, and the entity Home Assistant will leave out", () => {
    const as = (stt: string[], tts: string[]) => visibleLines("wyoming", { identity: "the user 'ha'", refused: null, models: { stt, tts } });
    expect(as(["whisper-1"], ["kokoro", "piper"])).toEqual({
      groups: [
        { title: "1 speech to text model advertised to Home Assistant", names: ["whisper-1"] },
        { title: "2 text to speech voices advertised to Home Assistant", names: ["kokoro", "piper"] },
      ],
      warnings: [],
    });
    expect(as([], ["kokoro"]).warnings).toEqual([
      "No speech to text model is advertised to Home Assistant as the user 'ha': it will create only a text to speech entity, no speech to text entity.",
    ]);
    expect(as(["whisper-1"], []).warnings).toEqual([
      "No text to speech voice is advertised to Home Assistant as the user 'ha': it will create only a speech to text entity, no text to speech entity.",
    ]);
    expect(as([], []).warnings).toEqual([
      "Nothing is advertised to Home Assistant as the user 'ha': Home Assistant will find no services and add nothing. Check its Allowed models, and that a server offers speech to text or text to speech.",
    ]);
  });

  it("sums up the listener of every replica", () => {
    expect(statusSummary([{ ...off }])).toEqual({ tone: "off", text: "Off" });
    expect(statusSummary([{ ...off, state: "listening", address: "0.0.0.0", port: 11434 }])).toEqual({ tone: "ok", text: "Listening on 0.0.0.0:11434" });
    expect(statusSummary([{ ...off, state: "error", error: "Port 11434 is already in use" }])).toEqual({ tone: "error", text: "Port 11434 is already in use" });
    // an IPv6 bind address is bracketed next to its port
    expect(statusSummary([{ ...off, state: "listening", address: "::", port: 11434 }]).text).toBe("Listening on [::]:11434");
    expect(statusSummary([{ ...off, state: "listening", address: "fd00::5", port: 10300 }]).text).toBe("Listening on [fd00::5]:10300");
    const two = [{ ...off, state: "listening" as const, address: "0.0.0.0", port: 11434 }, { ...off, replica: "rmt-b", state: "error" as const, error: "in use" }];
    expect(statusSummary(two)).toEqual({ tone: "warn", text: "Listening on 1 of 2 replicas" });
  });

  it("edits speakers per voice and warns about a default speaker a voice lacks", () => {
    const map = parseVoiceSpeakers("kokoro: af_bella, am_adam\nbad line\npiper:\n tts-1 : alloy ");
    expect(map).toEqual({ kokoro: ["af_bella", "am_adam"], "tts-1": ["alloy"] });
    expect(formatVoiceSpeakers(map)).toBe("kokoro: af_bella, am_adam\ntts-1: alloy");
    expect(speakerWarnings({ voice_speakers: map, default_speaker: "alloy" })).toEqual(["The default speaker 'alloy' is not one of kokoro's speakers."]);
    expect(speakerWarnings({ voice_speakers: map, default_speaker: "" })).toEqual([]);
  });

  it("labels a request's source", () => {
    expect(sourceLabel("ollama")).toBe("via Ollama");
    expect(sourceLabel("wyoming")).toBe("via Wyoming");
    expect(sourceLabel(null)).toBeNull();
  });
});
