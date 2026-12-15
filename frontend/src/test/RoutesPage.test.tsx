import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "@/auth";
import { ToastProvider } from "@/components/ui/toast";
import RoutesPage, { DRAFTS_KEY } from "@/pages/RoutesPage";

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
    const add = await screen.findByRole("button", { name: "Add Incoming Model Request" });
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
    await screen.findByRole("button", { name: "Add Incoming Model Request" });
    await waitFor(() => expect(routeLoads).toBeGreaterThanOrEqual(2));
    expect(screen.getByRole("tab", { name: /All Flows 1/ })).toBeInTheDocument();
    expect(screen.getByTestId("flow-readout")).toHaveTextContent("1 rule on the canvas.");
  });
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

  it("saves a rule created on a custom workspace tab with that workspace and shows it there afterwards", async () => {
    window.localStorage.setItem("rmt-flow-workspaces", JSON.stringify(["Test 2"]));
    window.localStorage.setItem("rmt-flow-workspace", "Test 2");
    const posts = serve([rule(1, "elsewhere", "Default")]);
    mount();
    expect(await screen.findByRole("tab", { name: /Test 2 0/ })).toHaveAttribute("aria-selected", "true");
    // the page-level button files the rule under the open tab, not silently under Default
    fireEvent.click(screen.getByRole("button", { name: "New Routing Rule" }));
    expect(await screen.findByRole("combobox", { name: "Workspace" })).toHaveValue("Test 2");
    fireEvent.change(screen.getByLabelText("Requested model"), { target: { value: "coder" } });
    fireEvent.click(screen.getByRole("radio", { name: /Race multiple servers/ }));
    fireEvent.click(screen.getByLabelText("Race gpu-box"));
    fireEvent.click(screen.getByLabelText("Race cpu-box"));
    fireEvent.click(screen.getByRole("button", { name: "Create rule" }));
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0]).toMatchObject({ public_model_name: "coder", workspace: "Test 2" });
    // back from the server it sits on its own tab and is counted there, and All Flows shows both rules
    expect(await screen.findByRole("tab", { name: /Test 2 1/ })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tab", { name: /All Flows 2/ })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Default 1/ })).toBeInTheDocument();
  });

  it("filters the rule cards by workspace and shows every rule on All Flows", async () => {
    window.localStorage.setItem("rmt-routes-view", "cards");
    serve([rule(1, "alpha", "Default"), rule(2, "beta", "Test 2"), rule(3, "gamma", "Test 2")]);
    mount();
    await waitFor(() => expect(screen.getAllByTestId("rule-card")).toHaveLength(3));
    const tabs = screen.getByRole("tablist", { name: "Rule workspaces" });
    expect(tabs).toHaveTextContent("All Flows 3");
    fireEvent.click(screen.getByRole("tab", { name: /Test 2 2/ }));
    // (cards of the other workspaces fade out)
    await waitFor(() => expect(screen.getAllByTestId("rule-card").map((c) => c.textContent)).toEqual([expect.stringContaining("beta"), expect.stringContaining("gamma")]));
    fireEvent.click(screen.getByRole("tab", { name: /Default 1/ }));
    await waitFor(() => expect(screen.getAllByTestId("rule-card").map((c) => c.textContent)).toEqual([expect.stringContaining("alpha")]));
    fireEvent.click(screen.getByRole("tab", { name: /All Flows 3/ }));
    await waitFor(() => expect(screen.getAllByTestId("rule-card")).toHaveLength(3));
  });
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
    expect(narrator.querySelector("[data-testid=rule-scope]")).toHaveTextContent("🔊 Text to speech only");
    expect(narrator.querySelector("[data-testid=rule-scope-warning]")).toHaveTextContent("1 server cannot serve all of it");
    expect(narrator.querySelector("[data-testid=rule-scope-warning]")).toHaveAttribute("title", "gpu-box cannot serve Text to speech");
    expect(narrator).toHaveTextContent("If a Text to speech request asks for narrator");
    expect(speaker.querySelector("[data-testid=rule-scope]")).toBeNull();
    expect(speaker.querySelector("[data-testid=rule-serves]")).toHaveTextContent("🔊");
    expect(plain.querySelector("[data-testid=rule-serves]")).toBeNull(); // a plain LLM rule looks as it always did
  });
});
