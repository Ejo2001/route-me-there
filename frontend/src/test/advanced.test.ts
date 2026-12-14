import { describe, expect, it } from "vitest";
import {
  draftFromSettings,
  headerNameProblem,
  headerValueProblem,
  MASK,
  normalizeSettings,
  PARAM_SPECS,
  parseExtraBody,
  parseParamValue,
  providerNotes,
  scrubHeaderValues,
  settingsFromDraft,
  settingsProblems,
  settingsSummary,
} from "@/lib/advanced";
import type { Backend, Route, TargetSettings } from "@/lib/api";
import { routeToInput } from "@/lib/api";
import { compileFlow, copySettingsToMembers, flowFromRoute, isDirty, linkBlock, newFlow, newStep, nodeId, planTestRun, scrubFlowSecrets, setStepSettings, syncLinked, type Flow } from "@/lib/flow";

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
    expect(settingsSummary(stored)).toBe("temperature, 1 header");
    expect(settingsSummary({ ...stored, thinking: { level: "off", mode: "default" } })).not.toContain("X-Tenant");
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
});
