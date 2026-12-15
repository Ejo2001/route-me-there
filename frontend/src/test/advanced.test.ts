import { describe, expect, it } from "vitest";
import {
  appliedSentence,
  B64_EXTRA_BODY,
  draftFromSettings,
  extraBodyPlaceholder,
  headerNameProblem,
  headerValueProblem,
  MASK,
  normalizeSettings,
  PARAM_SPECS,
  parseExtraBody,
  parseParamValue,
  partsFor,
  partsSummary,
  providerNotes,
  scrubHeaderValues,
  settingsFromDraft,
  settingsProblems,
  settingsSummary,
} from "@/lib/advanced";
import type { Backend, Capability, Route, TargetSettings } from "@/lib/api";
import { routeToInput } from "@/lib/api";
import {
  cardRequestTypes,
  compileCards,
  compileFlow,
  copySettingsToMembers,
  flowFromRoute,
  groupCards,
  isDirty,
  linkBlock,
  newFlow,
  newStep,
  nodeId,
  planTestRun,
  scrubFlowSecrets,
  setStepSettings,
  syncLinked,
  targetRequestTypes,
  type Flow,
} from "@/lib/flow";

const backend = (id: number, name: string): Backend => ({
  id, name, provider_type: "vllm", base_url: `http://${name}:8000`, health_check_path: "/health", status: "ONLINE", last_latency_ms: 5,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: ["qwen3"], models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "", updated_at: "",
});
const byId = new Map([1, 2, 3].map((id) => [id, backend(id, `box-${id}`)]));
const route = (over: Partial<Route> = {}): Route => ({
  id: 7, public_model_name: "assist", routing_mode: "PRIMARY_FALLBACK", primary_backend_id: 1, primary_upstream_model: "assist", fallback_backend_id: null,
  fallback_upstream_model: null, offline_policy: "FAIL_IMMEDIATELY", fallback_wake_primary: false, fallback_wake_if_sleeping: false, is_enabled: true, workspace: "Default", race_targets: [],
  race_strategy: "complete", timeout_seconds: null, primary_backend_name: "box-1", fallback_backend_name: null, created_at: "", updated_at: "", ...over,
});
const noThinking: TargetSettings = { v: 1, thinking: { level: "off", mode: "override" } };
const stored: TargetSettings = { v: 1, params: [{ name: "temperature", value: 0.2, mode: "override" }], headers: [{ name: "X-Tenant", value: MASK, ref: "7:primary" }] };

describe("advanced settings: validation", () => {
  it("range-checks every parameter like the server", () => {
    const spec = (name: string) => PARAM_SPECS.find((s) => s.name === name)!;
    expect(parseParamValue(spec("temperature"), "2.1").problem).toMatch(/0 to 2/);
    expect(parseParamValue(spec("temperature"), "0.4")).toEqual({ value: 0.4, problem: null });
    expect(parseParamValue(spec("top_k"), "1.5").problem).toMatch(/whole number/);
    expect(parseParamValue(spec("max_tokens"), "0").problem).toBeTruthy();
    expect(parseParamValue(spec("repetition_penalty"), "0").problem).toBeTruthy();
    expect(parseParamValue(spec("repetition_penalty"), "1.1").value).toBe(1.1);
    expect(parseParamValue(spec("seed"), "-3").value).toBe(-3);
    expect(parseParamValue(spec("stop"), "END").value).toBe("END");
    expect(parseParamValue(spec("stop"), "a\nb").value).toEqual(["a", "b"]);
    expect(parseParamValue(spec("stop"), "a\nb\nc\nd\ne").problem).toMatch(/at most 4/);
    expect(parseParamValue(spec("presence_penalty"), "abc").problem).toMatch(/number/);
  });

  it("refuses the headers RMT sets itself and values that cannot be sent, without quoting values", () => {
    for (const name of ["Authorization", "x-api-key", "X-Goog-Api-Key", "anthropic-version", "Cookie", "Host", "Content-Type", "Connection", "x-rmt-anything"]) {
      expect(headerNameProblem(name), name).toMatch(/set by RMT itself/);
    }
    expect(headerNameProblem("bad header")).toMatch(/not a valid HTTP header name/);
    expect(headerNameProblem("X-Tenant")).toBeNull();
    expect(headerValueProblem("top-secret\r\nX-Evil: 1")).toBe("No line breaks.");
    expect(headerValueProblem("café")).toBe("Printable ASCII characters only.");
    expect(headerValueProblem("x".repeat(4097))).toMatch(/4096/);
    expect(headerValueProblem(MASK)).toBeNull();
    const problems = settingsProblems({ headers: [{ name: "X-A", value: "1" }, { name: "x-a", value: "top-secret\n" }, { name: "Authorization", value: "Bearer" }] });
    expect(problems.join(" ")).toMatch(/listed twice/);
    expect(problems.join(" ")).toMatch(/set by RMT itself/);
    expect(problems.join(" ")).not.toMatch(/top-secret/);
    expect(settingsProblems({ headers: Array.from({ length: 21 }, (_, i) => ({ name: `X-H${i}`, value: "v" })) })).toContain("At most 20 custom headers.");
  });

  it("validates the extra body JSON", () => {
    expect(parseExtraBody("")).toEqual({ value: null, problem: null });
    expect(parseExtraBody("{not json").problem).toMatch(/not valid JSON/);
    expect(parseExtraBody("[1]").problem).toMatch(/JSON object/);
    expect(parseExtraBody('{"model": "x", "stream": true}').problem).toBe("Extra body may not set model, stream: RMT sets them itself.");
    expect(parseExtraBody(JSON.stringify({ blob: "x".repeat(16 * 1024) })).problem).toMatch(/at most 16384/);
    expect(parseExtraBody('{"chat_template_kwargs": {"enable_thinking": false}}').value).toEqual({ chat_template_kwargs: { enable_thinking: false } });
  });
});

describe("advanced settings: shape", () => {
  it("normalises empty settings to null and keeps masked values with their ref", () => {
    expect(normalizeSettings(null)).toBeNull();
    expect(normalizeSettings({ v: 1, params: [], headers: [], extra_body: {} })).toBeNull();
    expect(normalizeSettings(stored)).toEqual(stored);
    expect(settingsSummary(stored)).toBe("temp 0.2 · 1 header");
  });

  it("sums a target's settings up for its card: thinking first, values, never a header name or value", () => {
    const secret: TargetSettings = {
      v: 1,
      params: [{ name: "temperature", value: 0.2, mode: "override" }, { name: "max_tokens", value: 512, mode: "default" }, { name: "stop", value: ["</s>", "###"], mode: "override" }],
      thinking: { level: "off", mode: "override" },
      extra_body: { response_format: "b64_json" },
      headers: [{ name: "X-Tenant", value: MASK, ref: "7:primary" }, { name: "X-Typed", value: "typed-secret" }],
    };
    const summary = settingsSummary(secret);
    expect(summary).toBe("Thinking off · temp 0.2 · max tokens 512 · 2 stop sequences · extra body · 2 headers");
    for (const leak of ["X-Tenant", "X-Typed", "typed-secret", MASK]) expect(summary).not.toContain(leak);
    expect(settingsSummary({ v: 1, params: [{ name: "stop", value: "</s>", mode: "override" }] })).toBe("1 stop sequence");
    expect(partsSummary(secret, new Set(["params", "thinking"]))).toEqual(["temp 0.2", "max tokens 512", "2 stop sequences", "thinking off"]);
    expect(partsSummary(secret, new Set(["headers"]))).toEqual(["2 headers"]);
    expect(partsSummary(null, new Set(["params"]))).toEqual([]);
  });

  it("round-trips through the drawer draft", () => {
    const settings: TargetSettings = {
      v: 1,
      params: [{ name: "temperature", value: 0.3, mode: "default" }, { name: "stop", value: ["</s>", "###"], mode: "override" }],
      thinking: { level: "off", mode: "override" },
      extra_body: { logit_bias: { "42": -100 } },
      headers: [{ name: "X-Tenant", value: MASK, ref: "7:primary" }],
    };
    const draft = draftFromSettings(settings);
    expect(draft.params.temperature).toEqual({ on: true, text: "0.3", mode: "default" });
    expect(draft.params.top_p.on).toBe(false);
    expect(settingsFromDraft(draft)).toEqual({ settings, problems: [] });
    const broken = { ...draft, params: { ...draft.params, top_k: { on: true, text: "-1", mode: "override" as const } }, extraBody: "{" };
    expect(settingsFromDraft(broken).problems).toHaveLength(2);
    expect(settingsFromDraft(draftFromSettings(null))).toEqual({ settings: null, problems: [] });
  });

  it("describes how each provider gets the thinking switch and what it does not take", () => {
    expect(providerNotes("vllm").thinking).toMatch(/enable_thinking/);
    expect(providerNotes("ollama").thinking).toMatch(/reasoning_effort/);
    expect(providerNotes("openai").unsupported).toEqual(["top_k", "min_p", "repetition_penalty"]);
    expect(providerNotes("anthropic").thinking).toMatch(/adaptive/);
    expect(providerNotes("gemini").thinking).toMatch(/thinkingLevel/);
    expect(providerNotes(undefined).unsupported).toEqual([]);
  });

  it("says per request type what is applied, as the server applies it", () => {
    const parts = (caps?: Capability[]) => [...partsFor(caps)].sort();
    expect(parts(["chat"])).toEqual(["extraBody", "headers", "params", "thinking"]);
    expect(parts(["completions"])).toEqual(["extraBody", "headers", "params"]);
    expect(parts(["tts"])).toEqual(["extraBody", "headers"]);
    expect(parts(["stt"])).toEqual(["headers"]); // always an upload
    expect(parts(["embeddings"])).toEqual([]);
    expect(parts(undefined)).toEqual(["extraBody", "headers", "params", "thinking"]);

    expect(appliedSentence(["tts"])).toBe("Applied to the text-to-speech requests RMT sends to this target: custom headers and extra body.");
    expect(appliedSentence(["chat", "completions", "embeddings"])).toBe(
      "Applied to the chat and completions requests RMT sends to this target: parameters, thinking (chat only), custom headers and extra body. Embeddings requests pass unchanged.",
    );
    expect(appliedSentence(["chat"])).toBe("Applied to the chat requests RMT sends to this target: parameters, thinking, custom headers and extra body.");
    expect(appliedSentence(["completions"])).toBe("Applied to the completions requests RMT sends to this target: parameters, custom headers and extra body.");
    expect(appliedSentence(["stt"])).toBe("Applied to the speech-to-text requests RMT sends to this target: custom headers (uploads take no extra body).");
    expect(appliedSentence(["image"])).toBe("Applied to the image requests RMT sends to this target: custom headers and extra body. An image edit is an upload: it gets the custom headers only.");
    expect(appliedSentence(["classify", "tts"])).toBe("Applied to the classification and text-to-speech requests RMT sends to this target: custom headers and extra body.");
    expect(appliedSentence(["chat", "completions", "stt", "tts"])).toBe(
      "Applied to the requests RMT sends to this target: chat and completions get parameters, thinking (chat only), custom headers and extra body; speech-to-text gets custom headers (uploads take no extra body); text-to-speech gets custom headers and extra body.",
    );
    expect(appliedSentence(["embeddings"])).toBe("This target is sent embeddings requests here, and they pass unchanged: none of these settings are applied.");
    expect(appliedSentence(undefined)).toMatch(/^Applied only to the requests RMT sends to this target: parameters and thinking to chat and completions/);
  });

  it("suggests an extra body that fits the target, as a placeholder only", () => {
    expect(extraBodyPlaceholder(["chat", "completions"], "vllm")).toContain('"chat_template_kwargs": { "enable_thinking": false }');
    expect(extraBodyPlaceholder(["chat"], "llamacpp")).toContain("enable_thinking");
    expect(extraBodyPlaceholder(undefined, undefined)).toContain("enable_thinking");
    expect(JSON.parse(extraBodyPlaceholder(["chat"], "ollama"))).toEqual({ reasoning_effort: "none" });
    expect(JSON.parse(extraBodyPlaceholder(["chat"], "openai"))).toEqual({ reasoning_effort: "none" });
    expect(JSON.parse(extraBodyPlaceholder(["chat"], "anthropic"))).toEqual({ thinking: { type: "disabled" } });
    expect(JSON.parse(extraBodyPlaceholder(["chat"], "gemini"))).toEqual({ generationConfig: { thinkingConfig: { thinkingLevel: "MINIMAL" } } });
    expect(extraBodyPlaceholder(["chat", "image"], "gemini")).toContain("thinkingConfig"); // chat comes first
    expect(extraBodyPlaceholder(["image"], "openai_compat")).toBe(B64_EXTRA_BODY);
    expect(JSON.parse(extraBodyPlaceholder(["tts"], "piper"))).toEqual({ field: "value" });
    expect(JSON.parse(extraBodyPlaceholder(["classify"], "tei"))).toEqual({ field: "value" });
    expect(extraBodyPlaceholder(["stt"], "whispercpp")).toBe("");
    expect(extraBodyPlaceholder(["embeddings"], "tei")).toBe("");
  });

  it("never keeps a typed header value in a persisted draft", () => {
    const typed: TargetSettings = { headers: [{ name: "X-New", value: "typed-secret" }, { name: "X-Old", value: MASK, ref: "7:primary" }] };
    expect(scrubHeaderValues(typed)).toEqual({ headers: [{ name: "X-New", value: "" }, { name: "X-Old", value: MASK, ref: "7:primary" }] });
    expect(scrubHeaderValues(stored)).toBe(stored);
    const flow = newFlow({ key: "f", model: "m", kind: "group", group: { key: "g", members: [newStep({ backend_id: 1, settings: typed })] }, primary: newStep({ backend_id: 2, settings: typed }) });
    expect(JSON.stringify(scrubFlowSecrets(flow))).not.toContain("typed-secret");
  });
});

describe("advanced settings in flows", () => {
  it("round-trips every target kind through flowFromRoute and compileFlow", () => {
    const direct = route({ fallback_backend_id: 2, fallback_upstream_model: "assist", offline_policy: "FALLBACK_MODEL", primary_params: stored, fallback_params: noThinking });
    const compiled = compileFlow(flowFromRoute(direct), byId).input!;
    expect(compiled.primary_params).toEqual(stored);
    expect(compiled.fallback_params).toEqual(noThinking);
    for (const mode of ["RACE_FASTEST", "LOAD_BALANCE", "BALANCER"] as const) {
      const members = route({ routing_mode: mode, primary_backend_id: null, primary_upstream_model: null, race_targets: [
        { backend_id: 1, upstream_model_name: "assist", priority_weight: 1, wake_if_sleeping: false, params: { v: 1, params: [{ name: "seed", value: 1, mode: "override" }] } },
        { backend_id: 2, upstream_model_name: "assist", priority_weight: 1, wake_if_sleeping: false, params: null },
      ] });
      const out = compileFlow(flowFromRoute(members), byId).input!;
      expect(out.race_targets.map((t) => t.params), mode).toEqual([{ v: 1, params: [{ name: "seed", value: 1, mode: "override" }] }, null]);
      expect(out.primary_params, mode).toBeNull();
    }
    // routeToInput (used by the enable switch) keeps them too
    expect(routeToInput(direct).primary_params).toEqual(stored);
  });

  it("marks a rule dirty when only its settings change and blocks saving invalid settings", () => {
    const saved = flowFromRoute(route());
    const tuned = setStepSettings(saved, saved.primary!.key, noThinking);
    expect(isDirty(saved, saved, byId)).toBe(false);
    expect(isDirty(tuned, saved, byId)).toBe(true);
    const bad = setStepSettings(saved, saved.primary!.key, { headers: [{ name: "Authorization", value: "x" }] });
    expect(compileFlow(bad, byId).problems.join(" ")).toMatch(/Advanced settings of the Route to Server block: "Authorization" is set by RMT itself/);
    // cleared settings are sent as null so the server clears them as well
    expect(compileFlow(setStepSettings(tuned, saved.primary!.key, null), byId).input!.primary_params).toBeNull();
  });

  it("copies a member's settings to every member of its race, load balancer or group block", () => {
    const race = newFlow({ key: "r", model: "m", kind: "race", race: [newStep({ key: "a", backend_id: 1, settings: stored }), newStep({ key: "b", backend_id: 2 }), newStep({ key: "c", backend_id: 3, settings: noThinking })] });
    const copied = copySettingsToMembers(race, "a");
    expect(copied.race.map((s) => s.settings)).toEqual([stored, stored, stored]);
    expect(copied.race[1].settings).not.toBe(copied.race[0].settings); // independent copies
    const group = newFlow({ key: "g", model: "m", kind: "group", group: { key: "grp", members: [newStep({ key: "m1", backend_id: 1 }), newStep({ key: "m2", backend_id: 2, settings: noThinking })] } });
    expect(copySettingsToMembers(group, "m2").group!.members.map((m) => m.settings)).toEqual([noThinking, noThinking]);
    const balancer = newFlow({ key: "b", model: "m", kind: "balancer", balancer: {}, race: [newStep({ key: "x", backend_id: 1, settings: noThinking }), newStep({ key: "y", backend_id: 2 })] });
    expect(compileFlow(copySettingsToMembers(balancer, "x"), byId).input!.race_targets.map((t) => t.params)).toEqual([noThinking, noThinking]);
    const direct = newFlow({ key: "d", model: "m", primary: newStep({ key: "p", backend_id: 1, settings: stored }) });
    expect(copySettingsToMembers(direct, "p")).toBe(direct); // not a member of anything
  });

  it("keeps a shared block's settings in step in every rule wired into it", () => {
    const host = newFlow({ key: "host", model: "a", primary: newStep({ key: "hp", backend_id: 1, settings: noThinking }) });
    const hostId = nodeId.step("host", "hp");
    const other = linkBlock(newFlow({ key: "other", model: "b" }), { handle: "trigger:out" }, host.primary!, hostId);
    expect(other.primary?.settings).toEqual(noThinking);
    // equal settings after a JSON round trip (drafts in localStorage) are not "stale"
    expect(syncLinked(JSON.parse(JSON.stringify(other)) as Flow, hostId, host.primary!)).toBeNull();
    const retuned = setStepSettings(host, "hp", stored);
    expect(syncLinked(other, hostId, retuned.primary!)?.primary?.settings).toEqual(stored);
  });

  it("sends a wired draft's settings with the live test request", () => {
    const draft = newFlow({ key: "t", model: "assist", primary: newStep({ backend_id: 1, settings: noThinking }) });
    expect(planTestRun(draft, "", [draft], byId).route?.primary_params).toEqual(noThinking);
  });

  it("round-trips every card's settings through the group save (flowFromRoute → groupCards → compileCards)", () => {
    const voice = { ...backend(4, "piper"), provider_type: "piper" as const, capabilities: ["tts" as const] };
    const ids = new Map([...byId, [4, voice]]);
    const chatCard = route({ id: 7, primary_params: stored, fallback_backend_id: 2, fallback_upstream_model: "assist", offline_policy: "FALLBACK_MODEL", fallback_params: noThinking });
    const ttsCard = route({ id: 8, primary_backend_id: 4, primary_upstream_model: "voice", applies_to: ["tts"], primary_params: { v: 1, headers: [{ name: "X-Voice", value: MASK, ref: "8:primary" }], extra_body: { speed: 1.2 } } });
    const raceCard = route({ id: 9, routing_mode: "RACE_FASTEST", primary_backend_id: null, primary_upstream_model: null, applies_to: ["embeddings"], race_targets: [
      { backend_id: 1, upstream_model_name: "assist", priority_weight: 1, wake_if_sleeping: false, params: { v: 1, headers: [{ name: "X-A", value: MASK, ref: "9:b1" }] } },
      { backend_id: 3, upstream_model_name: "assist", priority_weight: 1, wake_if_sleeping: false, params: null },
    ] });
    const cards = groupCards([flowFromRoute(chatCard), flowFromRoute(ttsCard), flowFromRoute(raceCard)]);
    expect(cards.slice(1).every((c) => c.trigger === cards[0].key)).toBe(true); // one trigger, three cards
    const { inputs, problems } = compileCards(cards, ids);
    expect(problems).toEqual([]);
    expect(inputs!.map((i) => [i.primary_params, i.fallback_params])).toEqual([[stored, noThinking], [ttsCard.primary_params, null], [null, null]]);
    expect(inputs![2].race_targets.map((t) => t.params)).toEqual([raceCard.race_targets[0].params, null]);
  });

  it("sends a target only what its card handles: a card for every other type leaves out what other cards handle", () => {
    const llm = { ...backend(1, "llm"), capabilities: ["chat", "completions", "embeddings", "tts"] as Capability[] };
    const voice = { ...backend(2, "piper"), provider_type: "piper" as const, capabilities: ["tts"] as Capability[] };
    const host = newFlow({ key: "h", model: "assistant", primary: newStep({ key: "p", backend_id: 1 }), fallback: newStep({ key: "f", backend_id: 1 }) });
    const tts = newFlow({ key: "c", model: "assistant", trigger: "h", appliesTo: ["tts"], primary: newStep({ key: "q", backend_id: 2 }) });
    const cards = [host, tts];
    expect(cardRequestTypes(cards, host)).toEqual(["chat", "completions", "embeddings", "classify", "stt", "image", "video"]);
    expect(cardRequestTypes(cards, tts)).toEqual(["tts"]);
    expect(targetRequestTypes(cards, host, llm)).toEqual(["chat", "completions", "embeddings"]); // not tts: the Piper card has it
    expect(targetRequestTypes(cards, tts, voice)).toEqual(["tts"]);
    expect(targetRequestTypes(cards, host, undefined)).toBeUndefined(); // no server yet: not known
    expect(targetRequestTypes(cards, tts, llm)).toEqual(["tts"]);
    // the only card of a trigger takes every type; a card that handles nothing so far: not known yet, nothing is hidden
    expect(cardRequestTypes([host], host)).toBeNull();
    expect(targetRequestTypes([host], host, llm)).toEqual(["chat", "completions", "embeddings", "tts"]);
    expect(cardRequestTypes([{ ...host, appliesTo: [] }], { ...host, appliesTo: [] })).toBeNull();
    expect(cardRequestTypes([{ ...host, appliesTo: [] }, tts], { ...host, appliesTo: [] })).toBeNull();
    // a server that serves none of it: not known what it would get, so nothing is hidden
    expect(targetRequestTypes(cards, tts, { ...backend(3, "gpu"), capabilities: ["chat"] })).toBeUndefined();
  });
});
