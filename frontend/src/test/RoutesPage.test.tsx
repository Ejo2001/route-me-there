import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "@/auth";
import { ToastProvider } from "@/components/ui/toast";
import RoutesPage, { DRAFTS_KEY } from "@/pages/RoutesPage";
import { SLOW_TEST, SLOW_WAIT } from "@/test/timeouts";

const admin = { id: 1, username: "admin", role: "admin", is_active: true, can_create_keys: true, can_manage_routes: true, can_manage_backends: true, allowed_backends: ["*"], allowed_models: ["*"] };
const backend = { id: 5, name: "gpu-box", provider_type: "llamacpp", base_url: "http://gpu:8080", status: "ONLINE", last_latency_ms: 10, wol_enabled: false, is_enabled: true, discovered_models: ["llama3:8b"] };

function mount() {
  return render(
    <MemoryRouter>
      <AuthProvider>
        <ToastProvider>
          <RoutesPage />
        </ToastProvider>
      </AuthProvider>
    </MemoryRouter>,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  window.localStorage.clear();
});

describe("<RoutesPage /> unsaved canvas work", () => {
  // slow: the Model Routes page with its canvas, mounted twice (see timeouts.ts)
  it("keeps unsaved blocks through reloads of the rules and after leaving and reopening the page", async () => {
    let routeLoads = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
        if (url === "/api/auth/setup-status") return json({ needs_setup: false, database_url_forced: false, database_engine: "sqlite" });
        if (url === "/api/auth/me") return json(admin);
        if (url === "/api/admin/routes") {
          routeLoads += 1;
          return json([]);
        }
        if (url === "/api/admin/backends") return json([backend]);
        return json({ detail: "not found" }, 404);
      }),
    );
    const first = mount();
    const add = await screen.findByRole("button", { name: "Add Incoming Model Request" }, SLOW_WAIT); // the page and its canvas, first render
    await waitFor(() => expect(add).toBeEnabled());
    expect(screen.getByTestId("flow-readout")).toHaveTextContent("No custom rules yet");
    fireEvent.click(add);
    await waitFor(() => expect(screen.getByTestId("flow-readout")).not.toHaveTextContent("No custom rules yet"));
    const stored = Object.values(JSON.parse(window.localStorage.getItem(DRAFTS_KEY)!) as Record<string, { routeId: number | null }>);
    expect(stored).toHaveLength(1);
    expect(stored[0].routeId).toBeNull();
    // navigating away unmounts the page; coming back reloads the rules from the server (still none saved)
    first.unmount();
    mount();
    await screen.findByRole("button", { name: "Add Incoming Model Request" }, SLOW_WAIT); // the page and its canvas again
    await waitFor(() => expect(routeLoads).toBeGreaterThanOrEqual(2));
    expect(screen.getByRole("tab", { name: /All Flows 1/ })).toBeInTheDocument();
    expect(screen.getByTestId("flow-readout")).toHaveTextContent("1 rule on the canvas.");
  }, SLOW_TEST);
});

describe("<RoutesPage /> workspaces", () => {
  const rule = (id: number, name: string, workspace: string) => ({
    id, public_model_name: name, routing_mode: "RACE_FASTEST", primary_backend_id: null, primary_upstream_model: null, fallback_backend_id: null, fallback_upstream_model: null, offline_policy: "FAIL_IMMEDIATELY",
    fallback_wake_primary: false, fallback_wake_if_sleeping: false, is_enabled: true, workspace, race_targets: [], primary_backend_name: null, fallback_backend_name: null, created_at: "", updated_at: "",
  });
  const second = { ...backend, id: 6, name: "cpu-box" };

  function serve(saved: Array<ReturnType<typeof rule>>) {
    const posts: Array<Record<string, unknown>> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
        if (url === "/api/auth/setup-status") return json({ needs_setup: false, database_url_forced: false, database_engine: "sqlite" });
        if (url === "/api/auth/me") return json(admin);
        if (url === "/api/admin/routes" && init?.method === "POST") {
          const body = JSON.parse(String(init.body)) as Record<string, unknown>;
          posts.push(body);
          const created = { ...rule(saved.length + 1, String(body.public_model_name), String(body.workspace)), race_targets: [] };
          saved.push(created);
          return json(created, 201);
        }
        if (url === "/api/admin/routes") return json(saved);
        if (url === "/api/admin/backends") return json([backend, second]);
        return json({ detail: "not found" }, 404);
      }),
    );
    return posts;
  }

  // slow: the Model Routes page with its canvas, the rule form and a reload (see timeouts.ts)
  it("saves a rule created on a custom workspace tab with that workspace and shows it there afterwards", async () => {
    window.localStorage.setItem("rmt-flow-workspaces", JSON.stringify(["Test 2"]));
    window.localStorage.setItem("rmt-flow-workspace", "Test 2");
    const posts = serve([rule(1, "elsewhere", "Default")]);
    mount();
    expect(await screen.findByRole("tab", { name: /Test 2 0/ }, SLOW_WAIT)).toHaveAttribute("aria-selected", "true"); // the page and its canvas, first render
    // the page-level button files the rule under the open tab, not silently under Default
    fireEvent.click(screen.getByRole("button", { name: "New Routing Rule" }));
    expect(await screen.findByRole("combobox", { name: "Workspace" })).toHaveValue("Test 2");
    fireEvent.change(screen.getByLabelText("Requested model"), { target: { value: "coder" } });
    fireEvent.click(screen.getByRole("radio", { name: /Race multiple servers/ }));
    fireEvent.click(screen.getByLabelText("Race gpu-box"));
    fireEvent.click(screen.getByLabelText("Race cpu-box"));
    fireEvent.click(screen.getByRole("button", { name: "Create rule" }));
    await waitFor(() => expect(posts).toHaveLength(1), SLOW_WAIT); // the save, then a reload of every rule
    expect(posts[0]).toMatchObject({ public_model_name: "coder", workspace: "Test 2" });
    // back from the server it sits on its own tab and is counted there, and All Flows shows both rules
    expect(await screen.findByRole("tab", { name: /Test 2 1/ })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tab", { name: /All Flows 2/ })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Default 1/ })).toBeInTheDocument();
  }, SLOW_TEST);

  // slow: the Model Routes page, switching its workspace tabs (see timeouts.ts)
  it("filters the rule cards by workspace and shows every rule on All Flows", async () => {
    window.localStorage.setItem("rmt-routes-view", "cards");
    serve([rule(1, "alpha", "Default"), rule(2, "beta", "Test 2"), rule(3, "gamma", "Test 2")]);
    mount();
    await waitFor(() => expect(screen.getAllByTestId("rule-card")).toHaveLength(3));
    const tabs = screen.getByRole("tablist", { name: "Rule workspaces" });
    expect(tabs).toHaveTextContent("All Flows 3");
    fireEvent.click(screen.getByRole("tab", { name: /Test 2 2/ }));
    // (cards of the other workspaces fade out)
    await waitFor(() => expect(screen.getAllByTestId("rule-card").map((c) => c.textContent)).toEqual([expect.stringContaining("beta"), expect.stringContaining("gamma")]), SLOW_WAIT); // the other cards fade out
    fireEvent.click(screen.getByRole("tab", { name: /Default 1/ }));
    await waitFor(() => expect(screen.getAllByTestId("rule-card").map((c) => c.textContent)).toEqual([expect.stringContaining("alpha")]), SLOW_WAIT); // the other cards fade out
    fireEvent.click(screen.getByRole("tab", { name: /All Flows 3/ }));
    await waitFor(() => expect(screen.getAllByTestId("rule-card")).toHaveLength(3));
  }, SLOW_TEST);
});

describe("<RoutesPage /> rule cards for media and classification", () => {
  it("shows a rule's scope, warns about servers that cannot serve it, and shows what an unscoped rule's servers serve", async () => {
    window.localStorage.setItem("rmt-routes-view", "cards");
    const voice = { ...backend, id: 7, name: "kokoro", provider_type: "openai_compat", capabilities: ["tts"], discovered_models: ["af_heart"] };
    const llm = { ...backend, capabilities: ["chat", "completions", "embeddings"] };
    const base = { offline_policy: "FAIL_IMMEDIATELY", fallback_wake_primary: false, fallback_wake_if_sleeping: false, is_enabled: true, workspace: "Default", fallback_backend_id: null, fallback_upstream_model: null, primary_backend_name: null, fallback_backend_name: null, created_at: "", updated_at: "" };
    const routes = [
      { ...base, id: 1, public_model_name: "narrator", routing_mode: "LOAD_BALANCE", primary_backend_id: null, primary_upstream_model: null, applies_to: ["tts"], race_targets: [{ backend_id: 7, upstream_model_name: "af_heart", priority_weight: 1, wake_if_sleeping: false }, { backend_id: 5, upstream_model_name: "llama3:8b", priority_weight: 1, wake_if_sleeping: false }] },
      { ...base, id: 2, public_model_name: "speaker", routing_mode: "PRIMARY_FALLBACK", primary_backend_id: 7, primary_upstream_model: "af_heart", race_targets: [] },
      { ...base, id: 3, public_model_name: "plain", routing_mode: "PRIMARY_FALLBACK", primary_backend_id: 5, primary_upstream_model: "llama3:8b", race_targets: [] },
    ];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
        if (url === "/api/auth/setup-status") return json({ needs_setup: false, database_url_forced: false, database_engine: "sqlite" });
        if (url === "/api/auth/me") return json(admin);
        if (url === "/api/admin/routes") return json(routes);
        if (url === "/api/admin/backends") return json([llm, voice]);
        return json({ detail: "not found" }, 404);
      }),
    );
    mount();
    await waitFor(() => expect(screen.getAllByTestId("rule-card")).toHaveLength(3));
    const [narrator, speaker, plain] = ["narrator", "speaker", "plain"].map((name) => screen.getAllByTestId("rule-card").find((c) => c.textContent?.includes(name))!);
    expect(narrator.querySelector("[data-testid=rule-scope]")).toHaveTextContent("🔊 Handles: Text to speech");
    expect(narrator.querySelector("[data-testid=rule-scope-warning]")).toHaveTextContent("1 server cannot serve all of it");
    expect(narrator.querySelector("[data-testid=rule-scope-warning]")).toHaveAttribute("title", "gpu-box cannot serve Text to speech");
    expect(narrator).toHaveTextContent("If a Text to speech request asks for narrator");
    expect(speaker.querySelector("[data-testid=rule-scope]")).toBeNull();
    expect(speaker.querySelector("[data-testid=rule-serves]")).toHaveTextContent("🔊");
    expect(plain.querySelector("[data-testid=rule-serves]")).toBeNull(); // a plain LLM rule looks as it always did
  });
});

describe("<RoutesPage /> several rules of one name (one card each)", () => {
  const base = { routing_mode: "PRIMARY_FALLBACK", offline_policy: "FAIL_IMMEDIATELY", fallback_wake_primary: false, fallback_wake_if_sleeping: false, is_enabled: true, workspace: "Default", fallback_backend_id: null, fallback_upstream_model: null, primary_backend_name: null, fallback_backend_name: null, race_targets: [], race_strategy: "complete", timeout_seconds: null, created_at: "", updated_at: "" };
  const voice = { ...backend, id: 7, name: "piper", provider_type: "piper", capabilities: ["tts"], discovered_models: ["en_US-lessac"] };
  // the unsaved speech-to-text cards below are wired to it (a card only ever handles what its servers serve)
  const ears = { ...backend, id: 8, name: "whisper", provider_type: "whispercpp", capabilities: ["stt"], discovered_models: [], manual_models: ["whisper-1"] };
  const routes = [
    { ...base, id: 1, public_model_name: "assistant", primary_backend_id: 5, primary_upstream_model: "llama3:8b" },
    { ...base, id: 2, public_model_name: "assistant", primary_backend_id: 7, primary_upstream_model: "en_US-lessac", applies_to: ["tts"] },
    { ...base, id: 3, public_model_name: "plain", primary_backend_id: 5, primary_upstream_model: "llama3:8b" },
  ];

  function stub(onGroup?: (body: unknown) => unknown, list: object[] = routes) {
    const calls: Array<{ url: string; method: string; body: unknown }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        const body = init?.body ? JSON.parse(String(init.body)) : undefined;
        calls.push({ url, method, body });
        const json = (payload: unknown, status = 200) => new Response(JSON.stringify(payload), { status, headers: { "Content-Type": "application/json" } });
        if (url === "/api/auth/setup-status") return json({ needs_setup: false, database_url_forced: false, database_engine: "sqlite" });
        if (url === "/api/auth/me") return json(admin);
        if (url === "/api/admin/routes/group" && method === "PUT") return json(onGroup?.(body) ?? {});
        if (url === "/api/admin/routes" && method === "GET") return json(list);
        if (url === "/api/admin/routes/2" && method === "DELETE") return new Response(null, { status: 204 });
        if (url === "/api/admin/backends") return json([backend, voice, ears]);
        return json({ detail: "not found" }, 404);
      }),
    );
    return calls;
  }

  it("lists them as one card with a row per rule, and deletes one row on its own", async () => {
    window.localStorage.setItem("rmt-routes-view", "cards");
    const calls = stub();
    mount();
    const group = await screen.findByTestId("rule-name-card");
    expect(group).toHaveTextContent("assistant");
    expect(group).toHaveTextContent("2 rules · one per request type");
    const rows = group.querySelectorAll("[data-testid=rule-card]");
    expect(rows).toHaveLength(2);
    expect(rows[0].querySelector("[data-testid=rule-scope]")).toBeNull(); // every other request type: as rules always were
    expect(rows[1].querySelector("[data-testid=rule-scope]")).toHaveTextContent("Handles: Text to speech");
    expect(screen.getAllByTestId("rule-card")).toHaveLength(3); // "plain" is a card of its own
    fireEvent.click(rows[1].querySelector("[aria-label='Delete rule']")!);
    expect(await screen.findByText("Delete the rule for assistant (Text to speech)?")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(calls.some((c) => c.method === "DELETE")).toBe(true));
    expect(calls.filter((c) => c.method === "DELETE").map((c) => c.url)).toEqual(["/api/admin/routes/2"]);
  });

  async function triggerOf(id: string) {
    await screen.findByTestId("flow-canvas", undefined, SLOW_WAIT); // the page and its canvas, first render
    const trigger = await waitFor(() => {
      const el = document.querySelector<HTMLElement>(`.react-flow__node[data-id="${id}:trigger"]`);
      if (!el) throw new Error("no node yet");
      return el;
    });
    return { trigger, chip: (type: string) => trigger.querySelector<HTMLElement>(`[data-testid=request-type-${type}]`)! };
  }
  const draftOf = (key: string) => (JSON.parse(window.localStorage.getItem(DRAFTS_KEY) ?? "{}") as Record<string, Record<string, unknown>>)[key];

  // slow: the Model Routes page with its canvas, through several saves of the draft (see timeouts.ts)
  it("switches a type off at once, and an unscoped rule switched back on is saved exactly as before", async () => {
    stub();
    mount();
    const { trigger, chip } = await triggerOf("route-3");
    // gpu-box serves chat, completions and embeddings: only those are offered, all on
    expect([...trigger.querySelectorAll("[data-testid^=request-type-]")].map((b) => b.getAttribute("data-testid"))).toEqual(["request-type-chat", "request-type-embeddings"]);
    fireEvent.click(chip("chat"));
    expect(screen.queryByTestId("switch-off-list")).toBeNull();
    await waitFor(() => expect(draftOf("route-3")?.appliesTo).toEqual(["embeddings"]));
    await waitFor(() => expect(trigger).toHaveTextContent("unsaved"));
    fireEvent.click(chip("chat"));
    await waitFor(() => expect(draftOf("route-3")).not.toHaveProperty("appliesTo"));
    await waitFor(() => expect(trigger).not.toHaveTextContent("unsaved"));
  }, SLOW_TEST);

  // slow: the Model Routes page with its canvas, a confirmation and several draft saves (see timeouts.ts)
  it("asks before switching off a type a saved card's own list names when that leaves it handling nothing", async () => {
    stub();
    mount();
    const { trigger, chip } = await triggerOf("route-1");
    expect(chip("tts")).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(chip("tts"));
    expect(await screen.findByText("Switch off Text to speech for “assistant”?")).toBeInTheDocument();
    expect(screen.getByTestId("switch-off-list")).toHaveTextContent("The piper card stops handling Text to speech: it would handle nothing");
    fireEvent.click(screen.getByRole("button", { name: "Switch off" }));
    await waitFor(() => expect(draftOf("route-2")?.appliesTo).toEqual([]));
    await waitFor(() => expect(trigger).toHaveTextContent("unsaved"));
    // on again: the Piper card has text to speech back, exactly as saved
    fireEvent.click(chip("tts"));
    await waitFor(() => expect(draftOf("route-2")?.appliesTo).toEqual(["tts"]));
    await waitFor(() => expect(trigger).not.toHaveTextContent("unsaved"));
  }, SLOW_TEST);

  // slow: the Model Routes page with its canvas, through a group save (see timeouts.ts)
  it("saves every card of the trigger in one request", async () => {
    // an unsaved card of the trigger (from an earlier session), wired to the "assistant" trigger
    const draft = { key: "fNew", routeId: null, model: "assistant", kind: "direct", primary: { key: "s1", backend_id: 8, upstream_model: "whisper-1", wake: false }, fallback: null, race: [], loose: [], enabled: true, workspace: "Default", trigger: "route-1", appliesTo: ["stt"] };
    window.localStorage.setItem(DRAFTS_KEY, JSON.stringify({ fNew: draft }));
    const calls = stub((body) => ({ public_model_name: "assistant", rules: (body as { rules: object[] }).rules.map((r, i) => ({ ...routes[0], ...r, id: i + 1 })), deleted: [] }));
    mount();
    await screen.findByTestId("flow-canvas", undefined, SLOW_WAIT); // the page and its canvas, first render
    // activate the draft card by clicking its block, then save from the readout
    const node = await waitFor(() => {
      const el = document.querySelector<HTMLElement>(`.react-flow__node[data-id="fNew:step:s1"]`);
      if (!el) throw new Error("no node yet");
      return el;
    });
    fireEvent.click(node);
    const save = await screen.findByRole("button", { name: /Save cards/ }, SLOW_WAIT);
    await waitFor(() => expect(save).toBeEnabled());
    fireEvent.click(save);
    await waitFor(() => expect(calls.some((c) => c.url === "/api/admin/routes/group")).toBe(true), SLOW_WAIT);
    const sent = calls.find((c) => c.url === "/api/admin/routes/group")!.body as { public_model_name: string; rules: Array<Record<string, unknown>> };
    expect(sent.public_model_name).toBe("assistant");
    expect(sent.rules.map((r) => [r.id, r.primary_backend_id, r.applies_to])).toEqual([[1, 5, undefined], [2, 7, ["tts"]], [undefined, 8, ["stt"]]]);
    expect(calls.filter((c) => (c.method === "POST" || c.method === "PUT") && c.url !== "/api/admin/routes/group")).toEqual([]); // nothing saved one by one
  }, SLOW_TEST);

  // slow: the Model Routes page with its canvas, through a group save (see timeouts.ts)
  it("sends every card's Advanced Settings with the group save, masked header values with their ref", async () => {
    const MASK = "•".repeat(8);
    const chatParams = { v: 1, thinking: { level: "off", mode: "override" }, params: [{ name: "temperature", value: 0.2, mode: "override" }], headers: [{ name: "X-Tenant", value: MASK, ref: "1:primary" }] };
    const ttsParams = { v: 1, headers: [{ name: "X-Voice", value: MASK, ref: "2:primary" }], extra_body: { speed: 1.1 } };
    const tuned = [{ ...routes[0], primary_params: chatParams }, { ...routes[1], primary_params: ttsParams }, routes[2]];
    // an unsaved speech-to-text card whose header was copied from the speech card (a mask and its ref, never a value)
    const draftParams = { v: 1, headers: [{ name: "X-Voice", value: MASK, ref: "2:primary" }] };
    const draft = { key: "fNew", routeId: null, model: "assistant", kind: "direct", primary: { key: "s1", backend_id: 8, upstream_model: "whisper-1", wake: false, settings: draftParams }, fallback: null, race: [], loose: [], enabled: true, workspace: "Default", trigger: "route-1", appliesTo: ["stt"] };
    window.localStorage.setItem(DRAFTS_KEY, JSON.stringify({ fNew: draft }));
    const calls = stub((body) => ({ public_model_name: "assistant", rules: (body as { rules: object[] }).rules.map((r, i) => ({ ...routes[0], ...r, id: i + 1 })), deleted: [] }), tuned);
    mount();
    await screen.findByTestId("flow-canvas", undefined, SLOW_WAIT); // the page and its canvas, first render
    const node = await waitFor(() => {
      const el = document.querySelector<HTMLElement>(`.react-flow__node[data-id="fNew:step:s1"]`);
      if (!el) throw new Error("no node yet");
      return el;
    });
    fireEvent.click(node);
    const save = await screen.findByRole("button", { name: /Save cards/ }, SLOW_WAIT);
    await waitFor(() => expect(save).toBeEnabled());
    fireEvent.click(save);
    await waitFor(() => expect(calls.some((c) => c.url === "/api/admin/routes/group")).toBe(true), SLOW_WAIT);
    const sent = calls.find((c) => c.url === "/api/admin/routes/group")!.body as { rules: Array<Record<string, unknown>> };
    expect(sent.rules.map((r) => [r.id, r.primary_params, r.fallback_params])).toEqual([[1, chatParams, null], [2, ttsParams, null], [undefined, draftParams, null]]);
  }, SLOW_TEST);
});
