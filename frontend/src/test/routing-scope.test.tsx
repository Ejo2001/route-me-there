import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AdvancedSettingsDrawer } from "@/components/AdvancedSettingsDrawer";
import { FlowCanvas, testKindFor } from "@/components/FlowCanvas";
import { RuleBuilderModal } from "@/components/RuleBuilderModal";
import { api, routeToInput, type Backend, type Route } from "@/lib/api";
import { compileFlow, describeFlow, flowFromRoute, newFlow, newStep, scopeWarnings, type Flow } from "@/lib/flow";
import { modelKind, scopeFit, scopeFitReason, scopeLabel, serverSuggestions } from "@/lib/media";
import { SLOW_TEST } from "@/test/timeouts";

const server = (id: number, name: string, over: Partial<Backend> = {}): Backend => ({
  id, name, provider_type: "openai_compat", base_url: `http://${name}:8000`, health_check_path: "/v1/models", status: "ONLINE", last_latency_ms: 10,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: [], models_synced_at: null, has_api_key: false, has_webhook_token: false,
  created_at: "", updated_at: "", capabilities: ["chat", "completions", "embeddings"], ...over,
});
const llm = server(1, "gpu-box", { provider_type: "llamacpp", discovered_models: ["llama3"] });
const kokoro = server(2, "kokoro", { capabilities: ["tts"], discovered_models: ["af_heart"], manual_models: ["bf_emma"] });
const judge = server(3, "judge", { provider_type: "tei", capabilities: ["embeddings", "classify"], discovered_models: ["sentiment"] });
const mixed = server(4, "omni", { capabilities: ["chat", "tts"] });
// draws and transcribes: the image and speech-to-text tests route to it (a rule only handles what its servers serve)
const studio = server(5, "studio", { capabilities: ["stt", "tts", "image"], discovered_models: ["narrator"] });
const backends = [llm, kokoro, judge, mixed, studio];
const byId = new Map(backends.map((b) => [b.id, b]));

const route = (over: Partial<Route> = {}): Route =>
  ({
    id: 9, public_model_name: "narrator", routing_mode: "PRIMARY_FALLBACK", primary_backend_id: 2, primary_upstream_model: "af_heart", fallback_backend_id: null, fallback_upstream_model: null,
    offline_policy: "FAIL_IMMEDIATELY", fallback_wake_primary: false, fallback_wake_if_sleeping: false, is_enabled: true, workspace: "Default", race_targets: [], race_strategy: "complete",
    timeout_seconds: null, primary_backend_name: "kokoro", fallback_backend_name: null, created_at: "", updated_at: "", ...over,
  }) as Route;

function renderCanvas(flows: Flow[]) {
  const onChange = vi.fn<(flow: Flow) => void>();
  render(<FlowCanvas flows={flows} dirtyKeys={new Set<string>()} activeKey={flows[0]?.key ?? null} backends={backends} allModels={["narrator"]} savingKey={null} onChange={onChange} onActivate={vi.fn()} onSave={vi.fn()} onDiscard={vi.fn()} onDelete={vi.fn()} onOpenBuilder={vi.fn()} />);
  return onChange;
}

beforeEach(() => window.localStorage.clear());
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("what a rule applies to", () => {
  it("round-trips through the flow, and a rule that never had one sends exactly what it always did", () => {
    const scoped = flowFromRoute(route({ applies_to: ["tts"] }));
    expect(scoped.appliesTo).toEqual(["tts"]);
    expect(compileFlow(scoped, byId).input?.applies_to).toEqual(["tts"]);
    const plain = flowFromRoute(route());
    expect(plain.appliesTo).toBeUndefined();
    expect(compileFlow(plain, byId).input).not.toHaveProperty("applies_to");
    expect(compileFlow({ ...scoped, appliesTo: null }, byId).input?.applies_to).toBeNull(); // switched back to every endpoint
    expect(routeToInput(route())).not.toHaveProperty("applies_to");
    expect(routeToInput(route({ applies_to: ["classify"] })).applies_to).toEqual(["classify"]);
  });

  it("names what a card handles and tests it with the matching request type", () => {
    expect(scopeLabel(null)).toBe("All request types");
    expect(scopeLabel(["tts", "chat"])).toBe("Chat, Text to speech");
    expect(scopeLabel(["classify"])).toBe("Classification");
    expect(testKindFor(["tts"])).toBe("tts");
    expect(testKindFor(["chat", "completions"])).toBe("chat");
    expect(testKindFor(null)).toBe("chat");
  });

  it("knows which servers fit a scope and why the others do not", () => {
    expect(scopeFit(kokoro, ["tts"]).fit).toBe("full");
    expect(scopeFit(llm, ["tts"])).toEqual({ fit: "none", missing: ["tts"] });
    expect(scopeFit(mixed, ["chat", "completions"])).toEqual({ fit: "partial", missing: ["completions"] });
    expect(scopeFit(llm, null).fit).toBe("full"); // a rule for every endpoint fits every server
    expect(scopeFitReason("gpu-box", scopeFit(llm, ["tts"]))).toBe("gpu-box cannot serve Text to speech");
    expect(scopeFitReason("omni", scopeFit(mixed, ["chat", "completions"]))).toBe("Completions requests will skip omni (it cannot serve them)");
    const group = newFlow({ key: "g", model: "narrator", kind: "group", appliesTo: ["tts"], group: { key: "gb", members: [newStep({ key: "m1", backend_id: 2 }), newStep({ key: "m2", backend_id: 1 })] } });
    expect(scopeWarnings(group, byId)).toEqual([{ stepKey: "m2", backendId: 1, fit: "none", reason: "gpu-box cannot serve Text to speech" }]);
    expect(scopeWarnings({ ...group, appliesTo: undefined }, byId)).toEqual([]);
  });

  it("names a server's models for what they are", () => {
    expect(modelKind(kokoro)).toBe("voice");
    expect(modelKind(judge)).toBe("embedding / classifier");
    expect(modelKind(server(5, "c", { capabilities: ["classify"] }))).toBe("classifier");
    expect(modelKind(llm)).toBe("model");
    expect(serverSuggestions(kokoro, null).tags).toEqual({ af_heart: "voice", bf_emma: "voice · manual" });
  });

  it("reads as a sentence of its own kind", () => {
    const flow = flowFromRoute(route({ applies_to: ["tts"] }));
    expect(describeFlow(flow, byId)).toBe("If a Text to speech request asks for `narrator` ➔ send to `kokoro` (`af_heart`) (error if unavailable).");
    expect(describeFlow(flowFromRoute(route()), byId)).toMatch(/^If requested model == `narrator` ➔ /);
  });
});

describe("the visual builder for media and classification", () => {
  // slow: the canvas through several servers and request types (see timeouts.ts)
  it("offers on the trigger only what its card's server serves, all on; its only card shows what it handles, no chips", () => {
    const flow = flowFromRoute(route({ primary_backend_id: 4, primary_upstream_model: "omni" }));
    const onChange = renderCanvas([flow]);
    expect(screen.queryByLabelText("Applies to")).toBeNull();
    // unmeasured React Flow nodes are hidden in jsdom (no accessible names there): queried by test id
    const chips = screen.getByTestId("trigger-request-types").querySelectorAll("button");
    expect([...chips].map((b) => [b.textContent, b.getAttribute("aria-pressed")])).toEqual([
      ["💬Chat & completions", "true"], ["🔊Text to speech", "true"], // omni serves chat (no completions) and text to speech
    ]);
    expect(screen.queryByTestId("request-type-all")).toBeNull();
    expect(screen.queryByTestId("handles-tts")).toBeNull();
    expect(screen.getByTestId("card-handles-list")).toHaveTextContent("💬Chat🔊Text to speech");
    // switching text to speech off: the rule keeps chat only, at once (nothing saved named text to speech)
    fireEvent.click(screen.getByTestId("request-type-tts"));
    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ appliesTo: ["chat"] }));
    expect(screen.queryByText(/Switch off/)).toBeNull();
  }, SLOW_TEST);

  it("shows a stored type its server cannot serve apart, and warns on the block, without rewriting the rule", () => {
    const flow = { ...flowFromRoute(route({ applies_to: ["tts"], primary_backend_id: 1 })) };
    const onChange = renderCanvas([flow]);
    expect(screen.queryByTestId("request-type-tts")).toBeNull(); // gpu-box does not serve it: not offered
    expect(screen.getByTestId("request-type-chat")).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByTestId("trigger-types-stale")).toHaveTextContent("Text to speech: not served by any wired server");
    expect(screen.getByTestId("scope-warning")).toHaveTextContent("gpu-box cannot serve Text to speech");
    expect(onChange).not.toHaveBeenCalled();
  });

  it("shows every server's capabilities in the picker and greys out those that cannot serve the rule", () => {
    renderCanvas([flowFromRoute(route({ applies_to: ["tts"] }))]);
    fireEvent.keyDown(screen.getByLabelText("Server"), { key: "ArrowDown" });
    const llmOption = screen.getByTestId("server-option-1");
    expect(llmOption).toHaveAttribute("data-disabled");
    expect(llmOption).toHaveTextContent("gpu-box cannot serve Text to speech");
    expect(within(llmOption).getByTestId("capability-icons")).toHaveTextContent("💬📝🧮");
    expect(screen.getByTestId("server-option-2")).not.toHaveAttribute("data-disabled");
    expect(screen.getByTestId("server-option-4")).not.toHaveAttribute("data-disabled"); // serves tts (and chat)
    expect(screen.getByTestId("server-option-2")).toHaveAccessibleDescription(/Serves: Text to speech/);
  });

  it("labels the models on a server: voices, and names listed by hand", () => {
    renderCanvas([flowFromRoute(route({ applies_to: ["tts"], primary_upstream_model: "narrator" }))]);
    fireEvent.focus(screen.getByLabelText("Model on this server"));
    const tags = screen.getAllByTestId("model-tag").map((t) => t.textContent);
    expect(tags).toEqual(["voice", "voice · manual"]);
  });

  it("explains on a race that media and classification are balanced, not raced", () => {
    const race = flowFromRoute(route({ routing_mode: "RACE_FASTEST", primary_backend_id: null, race_targets: [{ backend_id: 2, upstream_model_name: "x", priority_weight: 1, wake_if_sleeping: false }, { backend_id: 4, upstream_model_name: "x", priority_weight: 1, wake_if_sleeping: false }] }));
    renderCanvas([race]);
    expect(screen.getByTestId("race-balances-media")).toHaveTextContent("the race acts as a load balancer for them");
  });

  it("marks load balancer members that cannot serve the rule", () => {
    const balancer = flowFromRoute(route({ routing_mode: "BALANCER", primary_backend_id: null, applies_to: ["classify"], race_targets: [{ backend_id: 3, upstream_model_name: "sentiment", priority_weight: 1, wake_if_sleeping: false }, { backend_id: 1, upstream_model_name: "x", priority_weight: 1, wake_if_sleeping: false }] }));
    renderCanvas([balancer]);
    const node = within(screen.getByTestId("balancer-node"));
    expect(node.getByTestId("scope-warning")).toHaveTextContent("gpu-box cannot serve Classification");
    expect(node.getAllByTestId("capability-icons").map((i) => i.textContent)).toEqual(["🧮🏷️", "💬📝🧮"]);
  });
});

describe("the live test's request types", () => {
  async function testNode(flow: Flow) {
    renderCanvas([flow]);
    fireEvent.click(screen.getByRole("button", { name: "Add Test Request (Live Simulator)" }));
    return within(await screen.findByTestId("test-node"));
  }

  it("classifies and shows the labels as a bar list", async () => {
    const test = vi.spyOn(api.routes, "test").mockResolvedValue({
      request_id: "r", requested_model: "verdict", status_code: 200, backend: "judge", endpoint: "classify",
      classification: [{ index: 0, label: "positive", probs: [0.1, 0.9], num_classes: 2, labels: ["negative", "positive"] }],
    });
    const node = await testNode(flowFromRoute(route({ public_model_name: "verdict", primary_backend_id: 3, primary_upstream_model: "sentiment", applies_to: ["classify"] })));
    // wired to a trigger that takes Classification: the block starts on it
    expect(node.getByLabelText("Request type")).toHaveValue("classify");
    expect(node.queryByTestId("test-mode-hint")).toBeNull();
    expect(node.getByText("Text to Classify")).toBeInTheDocument();
    fireEvent.change(node.getByLabelText("Test prompt"), { target: { value: "Loved it" } });
    fireEvent.click(node.getByLabelText("Run Test"));
    expect(test.mock.calls[0][0]).toMatchObject({ model: "verdict", prompt: "Loved it", mode: "classify" });
    await waitFor(() => expect(node.getByTestId("test-label")).toHaveTextContent("positive"));
    const bars = node.getByLabelText("Probabilities for input 1"); // unmeasured nodes are hidden in jsdom: query by label
    expect([...bars.querySelectorAll("li")].map((li) => li.textContent)).toEqual(["negative10.0%", "positive90.0%"]);
    // nothing was picked: the block keeps following the trigger
    expect(JSON.parse(window.localStorage.getItem("rmt-flow-test-blocks")!)[0].mode).toBeUndefined();
    fireEvent.change(node.getByLabelText("Request type"), { target: { value: "chat" } });
    expect(node.getByTestId("test-mode-hint")).toHaveTextContent("The wired trigger takes Classification: pick “Classify” to try it.");
    expect(JSON.parse(window.localStorage.getItem("rmt-flow-test-blocks")!)[0]).toMatchObject({ mode: "chat" });
  });

  it("speaks: the audio plays in the block", async () => {
    const createObjectURL = vi.fn(() => "blob:audio-1");
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL, revokeObjectURL: vi.fn() }));
    const test = vi.spyOn(api.routes, "test").mockResolvedValue({ request_id: "r", requested_model: "narrator", status_code: 200, audio: { content_type: "audio/wav", b64: btoa("RIFF....WAVE"), bytes: 12 } });
    const node = await testNode(flowFromRoute(route({ applies_to: ["tts"] })));
    fireEvent.change(node.getByLabelText("Request type"), { target: { value: "tts" } });
    fireEvent.change(node.getByLabelText("Voice"), { target: { value: "Kore" } });
    fireEvent.click(node.getByLabelText("Run Test"));
    expect(test.mock.calls[0][0]).toMatchObject({ mode: "tts", voice: "Kore" });
    await waitFor(() => expect(node.getByLabelText("Spoken answer")).toHaveAttribute("src", "blob:audio-1"));
    expect(createObjectURL).toHaveBeenCalledWith(expect.any(Blob));
  });

  it("draws: an inline image is shown, a URL never is", async () => {
    const test = vi.spyOn(api.routes, "test").mockResolvedValueOnce({ request_id: "r", requested_model: "narrator", status_code: 200, image: { content_type: "image/png", b64: "iVBORw0KGgo=", count: 1 } });
    const node = await testNode(flowFromRoute(route({ primary_backend_id: 5, applies_to: ["image"] })));
    fireEvent.change(node.getByLabelText("Request type"), { target: { value: "image" } });
    fireEvent.click(node.getByLabelText("Run Test"));
    expect(test.mock.calls[0][0]).toMatchObject({ mode: "image", b64: true });
    await waitFor(() => expect(node.getByAltText("Generated image")).toHaveAttribute("src", "data:image/png;base64,iVBORw0KGgo="));
    test.mockResolvedValueOnce({ request_id: "r", requested_model: "narrator", status_code: 200, image: { url_withheld: true, count: 1 } });
    fireEvent.click(node.getByLabelText("Ask for base64 (b64_json)"));
    fireEvent.click(node.getByLabelText("Run Test"));
    await waitFor(() => expect(node.getByTestId("test-image-url")).toHaveTextContent("never loads"));
    expect(test.mock.calls[1][0]).toMatchObject({ mode: "image", b64: false });
    expect(node.queryByRole("img")).toBeNull();
  });

  it("transcribes an uploaded file and never runs without one", async () => {
    const transcribe = vi.spyOn(api.routes, "testTranscribe").mockResolvedValue({ request_id: "r", requested_model: "narrator", status_code: 200, transcript: "hello world" });
    const node = await testNode(flowFromRoute(route({ primary_backend_id: 5, applies_to: ["stt"] })));
    fireEvent.change(node.getByLabelText("Request type"), { target: { value: "stt" } });
    expect(node.getByLabelText("Run Test")).toBeDisabled();
    const file = new File([new Uint8Array([82, 73, 70, 70])], "clip.wav", { type: "audio/wav" });
    fireEvent.change(node.getByLabelText("Audio file to transcribe"), { target: { files: [file] } });
    fireEvent.change(node.getByLabelText("Language (optional)"), { target: { value: "sv" } });
    fireEvent.click(node.getByLabelText("Run Test"));
    expect(transcribe.mock.calls[0][0]).toMatchObject({ model: "narrator", file, filename: "clip.wav", language: "sv" });
    await waitFor(() => expect(node.getByTestId("test-transcript")).toHaveTextContent("hello world"));
    expect(JSON.stringify(JSON.parse(window.localStorage.getItem("rmt-flow-test-blocks")!))).not.toContain("clip.wav"); // the file is never stored
  });

  it("does not test video", async () => {
    const node = await testNode(flowFromRoute(route()));
    fireEvent.change(node.getByLabelText("Request type"), { target: { value: "video" } });
    expect(node.getByTestId("test-video-note")).toHaveTextContent("Video is experimental");
    expect(node.getByLabelText("Run Test")).toBeDisabled();
  });
});

describe("Advanced Settings of a media or classification target", () => {
  const open = (props: Partial<React.ComponentProps<typeof AdvancedSettingsDrawer>>) => {
    const onApply = vi.fn();
    render(<AdvancedSettingsDrawer open onOpenChange={() => {}} target="Route to Server · kokoro" backend={kokoro} settings={null} onApply={onApply} {...props} />);
    return { onApply, sheet: screen.getByTestId("advanced-settings") };
  };
  const extraBody = () => screen.getByLabelText("Extra body (JSON)") as HTMLTextAreaElement;

  it("shows a text-to-speech target only what it gets: no Parameters or Thinking, a note with a Why?, headers and the extra body", () => {
    const { sheet } = open({ capabilities: ["tts"] });
    expect(sheet).toHaveTextContent("Route to Server · kokoro. Applied to the text-to-speech requests RMT sends to this target: custom headers and extra body.");
    expect(screen.getByTestId("media-target-note")).toHaveTextContent("This target serves Text to speech here: parameters and thinking apply to chat and completions only, so they are not shown.");
    expect(within(screen.getByTestId("media-why")).getByText("Why?")).toBeInTheDocument();
    for (const kept of ["Custom headers", "Extra body"]) expect(within(sheet).getByRole("region", { name: kept })).toBeInTheDocument();
    for (const gone of ["Parameters", "Thinking"]) expect(within(sheet).queryByRole("region", { name: gone })).toBeNull();
    expect(screen.queryByLabelText("Set Temperature")).toBeNull();
    expect(screen.queryByLabelText("Thinking level")).toBeNull();
    expect(screen.queryByTestId("chat-only-note")).toBeNull();
    expect(screen.getByRole("button", { name: /Add header/ })).toBeEnabled();
    expect(extraBody()).toBeEnabled();
    expect(JSON.parse(extraBody().placeholder)).toEqual({ field: "value" }); // a neutral example, never chat_template_kwargs
    expect(extraBody().value).toBe("");
    expect(screen.queryByTestId("b64-suggestion")).toBeNull();
    expect(screen.queryByTestId("hidden-settings")).toBeNull();
  });

  it("suggests base64 images for an image target, in the placeholder and on request only", () => {
    open({ capabilities: ["image"] });
    expect(screen.getByTestId("advanced-settings")).toHaveTextContent("Applied to the image requests RMT sends to this target: custom headers and extra body. An image edit is an upload: it gets the custom headers only.");
    expect(JSON.parse(extraBody().placeholder)).toEqual({ response_format: "b64_json" });
    expect(extraBody().value).toBe(""); // a placeholder, never a default value
    fireEvent.click(screen.getByRole("button", { name: "Use it" }));
    expect(JSON.parse(extraBody().value)).toEqual({ response_format: "b64_json" });
    expect(screen.queryByTestId("b64-suggestion")).toBeNull();
  });

  it("leaves a speech-to-text target the custom headers only (uploads take no extra body)", () => {
    open({ capabilities: ["stt"] });
    expect(screen.getByTestId("advanced-settings")).toHaveTextContent("Applied to the speech-to-text requests RMT sends to this target: custom headers (uploads take no extra body).");
    expect(screen.getByTestId("media-target-note")).toHaveTextContent("Speech-to-text requests are uploads, so the extra body is not shown either.");
    expect(screen.getByRole("button", { name: /Add header/ })).toBeEnabled();
    expect(screen.queryByLabelText("Extra body (JSON)")).toBeNull();
  });

  it("says an embeddings-only target gets nothing at all", () => {
    open({ capabilities: ["embeddings"], backend: judge });
    expect(screen.getByTestId("media-target-note")).toHaveTextContent("embeddings requests pass unchanged: none of these settings are applied, so none are shown.");
    expect(screen.queryByRole("button", { name: /Add header/ })).toBeNull();
    expect(screen.queryByLabelText("Extra body (JSON)")).toBeNull();
  });

  it("keeps settings a target no longer gets visible and clearable, and never drops them behind the user's back", () => {
    const settings = { v: 1 as const, params: [{ name: "temperature" as const, value: 0.2, mode: "override" as const }], thinking: { level: "off" as const, mode: "override" as const }, extra_body: { speed: 1.1 } };
    const { onApply } = open({ capabilities: ["tts"], settings });
    expect(screen.getByTestId("hidden-settings")).toHaveTextContent("Also stored here but never sent to this target: temp 0.2, thinking off.");
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(onApply).toHaveBeenLastCalledWith(settings); // untouched while not cleared
    fireEvent.click(screen.getByRole("button", { name: "Clear them" }));
    expect(screen.queryByTestId("hidden-settings")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(onApply).toHaveBeenLastCalledWith({ v: 1, extra_body: { speed: 1.1 } }); // the extra body applies to speech: kept
  });

  it("shows a target sent chat and speech everything, with a note on the chat-only sections", () => {
    const { sheet } = open({ capabilities: ["chat", "tts"], backend: mixed, target: "Route to Server · omni" });
    expect(sheet).toHaveTextContent("chat gets parameters, thinking, custom headers and extra body; text-to-speech gets custom headers and extra body.");
    expect(screen.queryByTestId("media-target-note")).toBeNull();
    expect(screen.getByLabelText("Set Temperature")).toBeEnabled();
    expect(screen.getByLabelText("Thinking level")).toBeEnabled();
    expect(screen.getAllByTestId("chat-only-note").map((n) => n.textContent)).toEqual([
      "Chat and completions only: this target's text-to-speech requests never get them.",
      "Chat only: this target's text-to-speech requests never get it.",
    ]);
  });

  it("leaves a chat target as it was, with its provider's thinking switch as the extra body's example", () => {
    const { sheet } = open({ capabilities: ["chat", "completions", "embeddings"], backend: llm, target: "Route to Server · gpu-box" });
    expect(sheet).toHaveTextContent("Applied to the chat and completions requests RMT sends to this target: parameters, thinking (chat only), custom headers and extra body. Embeddings requests pass unchanged.");
    expect(screen.queryByTestId("media-target-note")).toBeNull();
    expect(screen.queryByTestId("chat-only-note")).toBeNull(); // embeddings are not media: no noise on an LLM card
    expect(screen.getByLabelText("Set Temperature")).toBeEnabled();
    expect(JSON.parse(extraBody().placeholder)).toEqual({ chat_template_kwargs: { enable_thinking: false } });
  });

  it("lays every parameter out on one row: switch, name with its range, value and a short mode", () => {
    open({ capabilities: ["chat"], backend: llm });
    const rows = screen.getAllByTestId("param-row");
    expect(rows).toHaveLength(10);
    const temperature = rows[0];
    expect(temperature).toHaveTextContent("Temperature0 to 2");
    expect(within(temperature).getByText("Temperature").parentElement).toHaveAttribute("title", "0 to 2. Lower is more focused, higher more varied.");
    for (const label of ["Set Temperature", "Temperature value", "Temperature mode"]) expect(within(temperature).getByLabelText(label)).toBeInTheDocument();
    expect([...within(temperature).getByLabelText("Temperature mode").querySelectorAll("option")].map((o) => [o.textContent, o.title])).toEqual([
      ["Override", "Override: always replaces what the client sent"],
      ["Default", "Default: only fills it in when the client sent nothing"],
    ]);
    expect(rows.map((r) => r.querySelector("span > span:last-child")?.textContent)).toEqual([
      "0 to 2", "0 to 1", "whole, 0 or more", "0 to 1", "whole, 1 or more", "-2 to 2", "-2 to 2", "more than 0 (1 = none)", "whole number", "up to 4, one per line",
    ]);
  });
});

describe("the rule form", () => {
  it("sets what the rule handles, only ever from what its servers serve", () => {
    render(
      <MemoryRouter>
        <RuleBuilderModal open onOpenChange={() => {}} initial={flowFromRoute(route({ primary_backend_id: 1, applies_to: ["tts"] }))} backends={backends} allModels={[]} onSaved={() => {}} />
      </MemoryRouter>,
    );
    // a saved rule for text to speech on a server that cannot speak: the form only offers what the server serves, so
    // text to speech is taken out, and the form says so
    const chips = within(screen.getByRole("group", { name: "Request types this rule handles" }));
    expect(chips.getAllByRole("button").map((b) => [b.textContent, b.getAttribute("aria-pressed")])).toEqual([["💬Chat", "false"], ["📝Completions", "false"], ["🧮Embeddings", "false"]]);
    expect(screen.getByTestId("handles-pruned")).toHaveTextContent("Text to speech was taken out of Handles: gpu-box does not serve it.");
    expect(screen.getByTestId("handles-mode")).toHaveTextContent("0 request types");
    expect(screen.queryByTestId("scope-warning")).toBeNull();
    fireEvent.click(chips.getByRole("button", { name: /Chat/ }));
    expect(screen.getByTestId("rule-sentence")).toHaveTextContent("If a Chat request asks for narrator");
  });
});

describe("layout-relevant states (no browser in CI: checked in the DOM)", () => {
  async function testNode(flow: Flow) {
    renderCanvas([flow]);
    fireEvent.click(screen.getByRole("button", { name: "Add Test Request (Live Simulator)" }));
    return within(await screen.findByTestId("test-node"));
  }

  it("keeps classification bars inside their track whatever the server sends (raw logits included)", async () => {
    vi.spyOn(api.routes, "test").mockResolvedValue({ request_id: "r", requested_model: "v", status_code: 200, classification: [{ index: 0, label: "yes", probs: [1.7, -0.2] }] });
    const node = await testNode(flowFromRoute(route({ public_model_name: "v", primary_backend_id: 3, applies_to: ["classify"] })));
    fireEvent.change(node.getByLabelText("Request type"), { target: { value: "classify" } });
    fireEvent.click(node.getByLabelText("Run Test"));
    const bars = await waitFor(() => node.getByLabelText("Probabilities for input 1"));
    const fills = [...bars.querySelectorAll("li span[aria-hidden] > span")] as HTMLElement[];
    expect(fills.map((f) => f.style.width)).toEqual(["100%", "0%"]);
    expect(bars.querySelectorAll("li")[0].textContent).toContain("yes"); // without labels the winner is named, the rest are "class N"
    expect(bars.querySelectorAll("li")[1].textContent).toContain("class 1");
  });

  it("never draws an image type it does not know, and says why", async () => {
    vi.spyOn(api.routes, "test").mockResolvedValue({ request_id: "r", requested_model: "n", status_code: 200, image: { content_type: "image/svg+xml", b64: "PHN2Zz4=", count: 1 } });
    const node = await testNode(flowFromRoute(route({ primary_backend_id: 5, applies_to: ["image"] })));
    fireEvent.change(node.getByLabelText("Request type"), { target: { value: "image" } });
    fireEvent.click(node.getByLabelText("Run Test"));
    await waitFor(() => expect(node.getByTestId("test-image-type")).toHaveTextContent("PNG, JPEG, GIF and WebP only"));
    expect(node.queryByAltText("Generated image")).toBeNull();
  });

  it("wraps warnings instead of clipping them, in light and dark mode", () => {
    renderCanvas([flowFromRoute(route({ applies_to: ["tts"], primary_backend_id: 1 }))]);
    const warning = screen.getByTestId("scope-warning");
    expect(warning.className).toContain("text-amber-700");
    expect(warning.className).toContain("dark:text-amber-300");
    expect(warning.className).not.toContain("truncate");
    expect(warning.className).not.toContain("whitespace-nowrap");
  });
});
