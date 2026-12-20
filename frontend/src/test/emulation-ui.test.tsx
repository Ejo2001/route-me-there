import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { EmulationSection } from "@/components/EmulationSection";
import { SpeechSessionTable } from "@/components/SpeechSessionTable";
import { TopologyGraph, type TopologyGraphProps } from "@/components/TopologyGraph";
import { initialRealtimeState, realtimeReducer, type BackendLive, type LiveEvent } from "@/lib/events";
import type { Emulation } from "@/lib/api";
import { card } from "@/test/emulation-helpers";

const WYOMING_OPTIONS = {
  v: 1, stt_model: "", stt_languages: ["en", "sv"], tts_languages: ["en"], default_speaker: "alloy", voice_speakers: {}, synthesize_streaming: true,
  max_audio_seconds: 60, max_text_chars: 5000, max_sentence_chars: 1000, max_session_sentences: 40, idle_timeout_s: 30, session_idle_timeout_s: 120,
  max_connection_s: 300, max_connections: 8,
};
const USERS = [
  { id: 1, username: "admin", role: "admin" },
  { id: 2, username: "homeassistant", role: "user" },
];
const KEYS = [
  { id: 7, name: "HA key", user_id: 2, username: "homeassistant" },
  { id: 8, name: "Admin key", user_id: 1, username: "admin" },
];

function cards(): Emulation[] {
  return [
    card({ status: [{ kind: "ollama", replica: "rmt-a", state: "listening", address: "0.0.0.0", port: 11434, error: null, since: 1, active_connections: 2, last_rejected: { ip: "172.17.0.1", at: 1765000000, reason: "not in the allow-list" } }], enabled: true }),
    card({ kind: "wyoming", label: "Wyoming speech", port: 10300, default_port: 10300, auth_mode: "none", auth_modes: ["none"], options: WYOMING_OPTIONS, status: [{ kind: "wyoming", replica: "rmt-a", state: "off", address: null, port: null, error: null, since: 1, active_connections: 0, last_rejected: null }] }),
  ];
}

type Visible = { identity: string; refused: string | null; models: Record<string, string[]> };
const SEES: Record<string, Visible> = {
  "ollama?api_key_id=7": { identity: "the API key 'HA key'", refused: null, models: { chat: ["llama3:latest", "qwen3:4b"] } },
  "ollama?api_key_id=8": { identity: "the API key 'Admin key'", refused: "The API key 'Admin key' is paused or revoked.", models: { chat: [] } },
  "ollama?user_id=2": { identity: "the user 'homeassistant'", refused: null, models: { chat: [] } },
  "wyoming?user_id=2": { identity: "the user 'homeassistant'", refused: null, models: { stt: [], tts: ["kokoro"] } },
  "wyoming?api_key_id=7": { identity: "the API key 'HA key'", refused: null, models: { stt: ["whisper-1"], tts: ["kokoro", "en_US-lessac-medium"] } },
  "wyoming?api_key_id=8": { identity: "the API key 'Admin key'", refused: null, models: { stt: [], tts: [] } },
};

function stub(current = cards(), sees: Record<string, Visible> = SEES) {
  const puts: Array<{ url: string; body: Record<string, unknown> }> = [];
  const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json" } });
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url === "/api/admin/users") return json(USERS);
    if (url === "/api/admin/keys") return json(KEYS);
    const preview = url.match(/^\/api\/admin\/emulations\/(\w+)\/visible\?(.*)$/);
    if (preview) return sees[`${preview[1]}?${preview[2]}`] ? json(sees[`${preview[1]}?${preview[2]}`]) : json({ detail: "There is no API key." }, 404);
    if (url.startsWith("/api/admin/emulations/") && init?.method === "PUT") {
      const body = JSON.parse(String(init.body));
      puts.push({ url, body });
      const kind = url.split("/").pop();
      if (body.port === 11666) return json({ detail: [{ loc: ["body", "port"], msg: "Port 11666 is already used by the Wyoming speech emulation.", type: "value_error" }] }, 422);
      const updated = { ...current.find((c) => c.kind === kind)!, ...body, acting_name: body.acting_kind ? "homeassistant" : null, updated_at: "2026-12-18T20:00:00" };
      current = current.map((c) => (c.kind === kind ? updated : c));
      return json(updated);
    }
    return json({ emulations: current, replica: "rmt-a" });
  }));
  return puts;
}

afterEach(() => vi.unstubAllGlobals());

describe("<EmulationSection />", () => {
  it("shows each emulation's state, exposure and last refused address", async () => {
    stub();
    render(<EmulationSection reservedPorts={[8443, 8000]} />);
    const ollama = await screen.findByRole("form", { name: "Ollama API" });
    expect(within(ollama).getByTestId("emulation-ollama-status")).toHaveTextContent("Listening on 0.0.0.0:11434");
    expect(within(ollama).getByTestId("emulation-ollama-rejected")).toHaveTextContent("Last rejected: 172.17.0.1 (not in the allow-list)");
    expect(within(ollama).getByTestId("emulation-ollama-exposure")).toHaveTextContent("with an RMT API key");
    expect(within(ollama).getByText(/Empty: anyone who can reach the port can connect and try keys/)).toBeInTheDocument();
    expect(within(ollama).queryByText(/a key is still needed/)).toBeNull();
    expect(within(ollama).getByLabelText("Max connections per address")).toBeInTheDocument();
    // the page runs on localhost (jsdom), which Home Assistant cannot use
    expect(window.location.hostname).toBe("localhost");
    expect(within(ollama).getByTestId("emulation-ollama-exposure")).toHaveTextContent("Enter in Home Assistant: http://<this machine's LAN address>:11434");
    expect(within(ollama).getByTestId("emulation-ollama-exposure")).not.toHaveTextContent("http://localhost");
    expect(within(ollama).getByTestId("emulation-ollama-address-hint")).toHaveTextContent("LAN address");
    // Ollama with a key: nobody to act as
    expect(within(ollama).getByLabelText("Acts as")).toBeDisabled();
    const wyoming = screen.getByRole("form", { name: "Wyoming speech" });
    expect(within(wyoming).getByTestId("emulation-wyoming-status")).toHaveTextContent("Off");
    expect(within(wyoming).getByLabelText("Authentication")).toBeDisabled();
    expect(within(wyoming).getByText(/has no authentication/)).toBeInTheDocument();
    expect(within(wyoming).getByRole("switch", { name: "Enable the Wyoming speech emulation" })).toHaveAttribute("aria-checked", "false");
  });

  it("explains what is missing before Wyoming can be switched on, then saves it", async () => {
    const puts = stub();
    render(<EmulationSection reservedPorts={[8443, 8000]} />);
    const wyoming = await screen.findByRole("form", { name: "Wyoming speech" });
    fireEvent.click(within(wyoming).getByRole("switch", { name: "Enable the Wyoming speech emulation" }));
    const save = within(wyoming).getByRole("button", { name: /Save Wyoming speech/ });
    expect(save).toBeDisabled();
    const blockers = within(wyoming).getByTestId("submit-blockers");
    expect(blockers).toHaveTextContent("an allow-list is required");
    expect(blockers).toHaveTextContent("choose who");
    fireEvent.change(within(wyoming).getByLabelText("Allow-list (one address or network per line)"), { target: { value: "192.168.1.20" } });
    const acting = within(wyoming).getByLabelText("Acts as") as HTMLSelectElement;
    expect([...acting.options].map((o) => o.textContent)).toEqual(["Nobody chosen", "admin (admin: no limits)", "homeassistant", "HA key (homeassistant)", "Admin key (admin)"]);
    fireEvent.change(acting, { target: { value: "user:2" } });
    expect(within(wyoming).getByTestId("emulation-wyoming-exposure")).toHaveTextContent("Anyone from 192.168.1.20 can use port 10300 of every IPv4 interface without a key, as user 'homeassistant'");
    expect(within(wyoming).getByTestId("emulation-wyoming-exposure")).toHaveTextContent("bridge gateway");
    expect(within(wyoming).getByTestId("emulation-wyoming-exposure")).toHaveTextContent("Host <this machine's LAN address>, port 10300");
    expect(within(wyoming).getByTestId("emulation-wyoming-address-hint")).toHaveTextContent("LAN address");
    expect(save).toBeEnabled();
    fireEvent.click(save);
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0].url).toBe("/api/admin/emulations/wyoming");
    expect(puts[0].body).toMatchObject({ enabled: true, allow_cidrs: ["192.168.1.20"], auth_mode: "none", acting_kind: "user", acting_user_id: 2, port: 10300 });
    expect(await within(wyoming).findByText("Saved")).toBeInTheDocument();
  });

  it("edits Wyoming's speakers and limits and shows the server's refusal", async () => {
    const puts = stub();
    render(<EmulationSection reservedPorts={[8443, 8000]} />);
    const wyoming = await screen.findByRole("form", { name: "Wyoming speech" });
    fireEvent.change(within(wyoming).getByLabelText("Speakers per voice (voice: speaker, speaker)"), { target: { value: "kokoro: af_bella, am_adam" } });
    expect(within(wyoming).getByText("The default speaker 'alloy' is not one of kokoro's speakers.")).toBeInTheDocument();
    fireEvent.change(within(wyoming).getByLabelText("Idle timeout inside a streamed reply (seconds)"), { target: { value: "180" } });
    fireEvent.click(within(wyoming).getByRole("switch", { name: "Stream speech sentence by sentence" }));
    fireEvent.click(within(wyoming).getByRole("button", { name: /Save Wyoming speech/ }));
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0].body.options).toMatchObject({ voice_speakers: { kokoro: ["af_bella", "am_adam"] }, session_idle_timeout_s: 180, synthesize_streaming: false });

    const ollama = screen.getByRole("form", { name: "Ollama API" });
    fireEvent.change(within(ollama).getByLabelText("Port (default 11434)"), { target: { value: "8000" } });
    expect(within(ollama).getByTestId("submit-blockers")).toHaveTextContent("Port 8000 is one of RMT's own listeners");
    fireEvent.change(within(ollama).getByLabelText("Port (default 11434)"), { target: { value: "11666" } });
    fireEvent.click(within(ollama).getByRole("button", { name: /Save Ollama API/ }));
    expect(await within(ollama).findByRole("alert")).toHaveTextContent("port: Port 11666 is already used by the Wyoming speech emulation.");
  });

  it("warns about an admin identity as it is picked, before saving", async () => {
    stub();
    render(<EmulationSection reservedPorts={[]} />);
    const wyoming = await screen.findByRole("form", { name: "Wyoming speech" });
    const acting = within(wyoming).getByLabelText("Acts as") as HTMLSelectElement;
    const exposure = () => within(wyoming).getByTestId("emulation-wyoming-exposure");
    fireEvent.click(within(wyoming).getByLabelText("Enable the Wyoming speech emulation"));
    fireEvent.change(acting, { target: { value: "user:1" } });
    expect(exposure()).toHaveTextContent("That account is an admin");
    fireEvent.change(acting, { target: { value: "user:2" } });
    expect(exposure()).not.toHaveTextContent("admin");
    fireEvent.change(acting, { target: { value: "key:8" } });
    expect(exposure()).toHaveTextContent("That key belongs to an admin");
    fireEvent.change(acting, { target: { value: "key:7" } });
    expect(exposure()).not.toHaveTextContent("belongs to an admin");
  });

  function refusedWyoming(ip: string, code = "not_allowed"): Emulation {
    return card({
      kind: "wyoming", label: "Wyoming speech", port: 10300, default_port: 10300, enabled: true, auth_mode: "none", auth_modes: ["none"], allow_cidrs: ["192.168.1.20"],
      acting_kind: "user", acting_user_id: 2, acting_name: "homeassistant", options: WYOMING_OPTIONS,
      status: [{ kind: "wyoming", replica: "rmt-a", state: "listening", address: "0.0.0.0", port: 10300, error: null, since: 1, active_connections: 0, last_rejected: { ip, at: 1765000000, reason: code === "busy" ? "too many connections" : "not in the allow-list", code } }],
    });
  }
  const allowList = (form: HTMLElement) => within(form).getByLabelText("Allow-list (one address or network per line)") as HTMLTextAreaElement;

  it("lets an admin allow the last refused address: a Docker gateway is warned about, and only the draft changes", async () => {
    const puts = stub([refusedWyoming("172.17.0.1")]);
    render(<EmulationSection reservedPorts={[]} isAdmin />);
    const wyoming = await screen.findByRole("form", { name: "Wyoming speech" });
    fireEvent.click(within(wyoming).getByRole("button", { name: "Allow this address" }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Allow 172.17.0.1?");
    expect(dialog).toHaveTextContent("looks like a Docker bridge gateway");
    expect(dialog).toHaveTextContent("admits everyone who can reach the published port");
    expect(dialog).toHaveTextContent("Nothing changes until you save");
    fireEvent.click(within(dialog).getByRole("button", { name: "Add to the allow-list" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(allowList(wyoming).value).toBe("192.168.1.20\n172.17.0.1");
    expect(puts).toHaveLength(0); // the admin still saves
    expect(within(wyoming).queryByRole("button", { name: "Allow this address" })).toBeNull(); // the draft admits it now
    expect(within(wyoming).getByRole("button", { name: /Save Wyoming speech/ })).toBeEnabled();
  });

  it("asks without the Docker warning for another address, and Cancel changes nothing", async () => {
    stub([refusedWyoming("192.168.1.30")]);
    render(<EmulationSection reservedPorts={[]} isAdmin />);
    const wyoming = await screen.findByRole("form", { name: "Wyoming speech" });
    fireEvent.click(within(wyoming).getByRole("button", { name: "Allow this address" }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Allow 192.168.1.30?");
    expect(dialog).not.toHaveTextContent("Docker");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(allowList(wyoming).value).toBe("192.168.1.20");
  });

  it("offers nothing to allow to a non-admin, for a connection cap, or for an address the list already admits", async () => {
    stub([refusedWyoming("172.17.0.1")]);
    const { unmount } = render(<EmulationSection reservedPorts={[]} />);
    expect(await screen.findByTestId("emulation-wyoming-rejected")).toHaveTextContent("Last rejected: 172.17.0.1");
    expect(screen.queryByRole("button", { name: "Allow this address" })).toBeNull();
    unmount();
    stub([refusedWyoming("172.17.0.1", "busy")]);
    const second = render(<EmulationSection reservedPorts={[]} isAdmin />);
    expect(await screen.findByTestId("emulation-wyoming-rejected")).toHaveTextContent("too many connections");
    expect(screen.queryByRole("button", { name: "Allow this address" })).toBeNull();
    second.unmount();
    stub([refusedWyoming("192.168.1.20")]);
    render(<EmulationSection reservedPorts={[]} isAdmin />);
    expect(await screen.findByTestId("emulation-wyoming-rejected")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Allow this address" })).toBeNull();
  });

  it("shows a refused Ollama request with its status and reason, with nothing to allow", async () => {
    const refused = { ip: "192.168.1.20", at: 1765000000, reason: "Invalid or revoked API key.", code: "invalid_api_key", status: 401 };
    stub([card({ enabled: true, allow_cidrs: ["192.168.1.0/24"], status: [{ kind: "ollama", replica: "rmt-a", state: "listening", address: "0.0.0.0", port: 11434, error: null, since: 1, active_connections: 0, last_rejected: refused }] })]);
    render(<EmulationSection reservedPorts={[]} isAdmin />);
    const rejected = await screen.findByTestId("emulation-ollama-rejected");
    expect(rejected).toHaveTextContent(`Last rejected: 192.168.1.20 (HTTP 401: Invalid or revoked API key.) at ${new Date(1765000000 * 1000).toLocaleTimeString()}`);
    expect(screen.queryByRole("button", { name: "Allow this address" })).toBeNull();
  });

  it("shows the chat models the key Home Assistant uses gets, folded, before anything is saved", async () => {
    stub();
    render(<EmulationSection reservedPorts={[]} isAdmin />);
    const ollama = await screen.findByRole("form", { name: "Ollama API" });
    const preview = within(ollama).getByTestId("emulation-ollama-visible");
    expect(preview).toHaveTextContent("Choose the key Home Assistant uses");
    fireEvent.change(within(ollama).getByLabelText("Key Home Assistant uses"), { target: { value: "7" } });
    const summary = await within(preview).findByText("2 chat models visible to Home Assistant");
    const details = summary.closest("details")!;
    expect(details).not.toHaveAttribute("open");
    expect(within(details).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["llama3:latest", "qwen3:4b"]);
    expect(within(preview).queryByRole("alert")).toBeNull();
    // a key every request would refuse, with nothing to chat with
    fireEvent.change(within(ollama).getByLabelText("Key Home Assistant uses"), { target: { value: "8" } });
    expect(await within(preview).findByText("The API key 'Admin key' is paused or revoked.")).toBeInTheDocument();
    expect(within(preview).getByRole("alert")).toHaveTextContent("No chat model is visible to Home Assistant");
  });

  it("warns when the acting identity gets no chat model: Home Assistant offers only its own suggestions, which fail", async () => {
    stub();
    render(<EmulationSection reservedPorts={[]} isAdmin />);
    const ollama = await screen.findByRole("form", { name: "Ollama API" });
    fireEvent.change(within(ollama).getByLabelText("Authentication"), { target: { value: "none" } });
    expect(within(ollama).queryByLabelText("Key Home Assistant uses")).toBeNull(); // the acting identity is what it gets
    fireEvent.change(within(ollama).getByLabelText("Acts as"), { target: { value: "user:2" } });
    const warning = await within(within(ollama).getByTestId("emulation-ollama-visible")).findByRole("alert");
    expect(warning).toHaveTextContent("No chat model is visible to Home Assistant as the user 'homeassistant'");
    expect(warning).toHaveTextContent("only its own suggested models");
    expect(warning).toHaveTextContent("Model downloading failed");
  });

  it("shows what Wyoming advertises, and which entity Home Assistant will not create", async () => {
    stub();
    render(<EmulationSection reservedPorts={[]} isAdmin />);
    const wyoming = await screen.findByRole("form", { name: "Wyoming speech" });
    const preview = within(wyoming).getByTestId("emulation-wyoming-visible");
    expect(preview).toHaveTextContent("Choose who it acts as");
    const acting = within(wyoming).getByLabelText("Acts as");
    fireEvent.change(acting, { target: { value: "user:2" } });
    expect(await within(preview).findByText("1 text to speech voice advertised to Home Assistant")).toBeInTheDocument();
    expect(within(preview).getByRole("alert")).toHaveTextContent(
      "No speech to text model is advertised to Home Assistant as the user 'homeassistant': it will create only a text to speech entity, no speech to text entity.",
    );
    fireEvent.change(acting, { target: { value: "key:7" } });
    expect(await within(preview).findByText("1 speech to text model advertised to Home Assistant")).toBeInTheDocument();
    const voices = within(preview).getByText("2 text to speech voices advertised to Home Assistant").closest("details")!;
    expect(within(voices).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["kokoro", "en_US-lessac-medium"]);
    expect(within(preview).queryByRole("alert")).toBeNull();
    fireEvent.change(acting, { target: { value: "key:8" } });
    expect(await within(preview).findByRole("alert")).toHaveTextContent("Home Assistant will find no services");
  });

  it("warns when the acting identity was deleted", async () => {
    stub([card({ kind: "wyoming", label: "Wyoming speech", auth_mode: "none", auth_modes: ["none"], acting_kind: "key", identity_missing: true, options: WYOMING_OPTIONS })]);
    render(<EmulationSection reservedPorts={[]} />);
    expect(await screen.findByText(/API key this emulation acted as was deleted/)).toBeInTheDocument();
  });
});

describe("<SpeechSessionTable />", () => {
  it("shows one row per sentence, never any text", () => {
    render(
      <SpeechSessionTable
        detail={{
          kind: "tts_session", count: 2, failures: 0, stopped: "quota_exceeded",
          segments: [
            { backend: "pri", upstream_model: "voice-a", status: 200, fallback: false, affinity: null, ttft_ms: 120, duration_ms: 400, chars: 62, audio_bytes: 9600 },
            { backend: "bak", upstream_model: "voice-a", status: 200, fallback: true, affinity: "miss", ttft_ms: 90, duration_ms: 300, chars: 70, audio_bytes: 14400,
              converted: { from: { rate: 16000, width: 2, channels: 1 }, to: { rate: 24000, width: 2, channels: 1 } } },
          ],
        }}
      />,
    );
    expect(screen.getByText(/2 sentences, counted as one request; stopped early because a quota ran out/)).toBeInTheDocument();
    const rows = screen.getAllByTestId("session-segment");
    expect(rows[1]).toHaveTextContent("bak (fallback)");
    expect(rows[1]).toHaveTextContent("no, it failed over");
    expect(rows[1]).toHaveTextContent("converted 16 kHz · 16-bit · mono ➔ 24 kHz · 16-bit · mono");
  });
});

describe("emulated requests on the topology", () => {
  const live: BackendLive = { id: 1, name: "box", provider_type: "llamacpp", status: "ONLINE", latency_ms: 5, wol_enabled: false, mac_address: null };

  function graph(source?: string) {
    const ev = (type: string, payload: Record<string, unknown>): LiveEvent => ({ type, ts: 1, request_id: "r1", model: "llama3", ...(source ? { source } : {}), ...payload });
    let state = realtimeReducer(initialRealtimeState, { type: "event", event: ev("REQUEST_STARTED", { endpoint: "chat" }), now: 1000 });
    state = realtimeReducer(state, { type: "event", event: ev("ROUTE_DECISION", { backend_id: 1, routing_mode: "primary" }), now: 1001 });
    const props: TopologyGraphProps = {
      backends: [live], modelsByBackend: {}, totalModels: 0, edges: {}, inFlight: [state.inFlight.r1], now: 2000, activeStreams: 0, rpm: 0, totalRequests: 0,
      totalTokens: 0, requestsByBackend: {}, mode: null, apiKeys: [], keysSeen: {}, users: [], usersSeen: {}, anonymousRequests: 0, showKeys: false, showUsers: false, userFilter: null,
    };
    return render(<TopologyGraph {...props} />);
  }

  it("marks a request that came through an emulation on its server's line", () => {
    const ollama = graph("ollama");
    expect(screen.getByTestId("backend-source-1")).toHaveTextContent("ollama");
    ollama.unmount();
    graph();
    expect(screen.queryByTestId("backend-source-1")).toBeNull();
  });
});
