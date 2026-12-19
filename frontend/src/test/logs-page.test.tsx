import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { readFileSync } from "node:fs";
import path from "node:path";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "@/auth";
import { SpeechSessionTable } from "@/components/SpeechSessionTable";
import { ToastProvider } from "@/components/ui/toast";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { RequestLogEntry, SpeechSessionDetail } from "@/lib/api";
import SecurityAndLogs from "@/pages/SecurityAndLogs";

const admin = { id: 1, username: "admin", role: "admin", is_active: true, can_create_keys: true, can_manage_routes: true, can_manage_backends: true, allowed_backends: ["*"], allowed_models: ["*"], avatar_url: null };
const gateway = { name: "RMT Gateway", endpoint_slug: null, api_paths: ["/v1"], public_base_url: null, allow_v1_on_admin_port: false, require_api_keys: true, emulate_requested_model: true, log_chat_content: false, admin_port: 8443, admin_tls: true, api_port: 8000, api_tls: false, api_enabled: true, database_engine: "sqlite", database_url_forced: false, updated_at: null };

const SESSION: SpeechSessionDetail = {
  kind: "tts_session", count: 2, failures: 0, stopped: "timeout",
  segments: [
    { backend: "tts box", upstream_model: "kokoro", status: 200, fallback: false, affinity: null, ttft_ms: 12, duration_ms: 120, chars: 48, audio_bytes: 4096 },
    { backend: "tts box", upstream_model: "kokoro", status: 200, fallback: false, affinity: "hit", ttft_ms: 10, duration_ms: 90, chars: 30, audio_bytes: 2048 },
  ],
};

function row(fields: Partial<RequestLogEntry>): RequestLogEntry {
  return {
    id: 1, timestamp: "2026-12-19T10:00:00Z", public_model_name: "llama3", requested_model: "llama3", upstream_model: null, routing_mode: "primary",
    routed_backend_id: 1, routed_backend_name: "tts box", fallback_used: false, race_candidates_count: 1, wol_triggered: false, status_code: 200,
    ttft_ms: 10, total_duration_ms: 100, prompt_tokens: 0, completion_tokens: 0, total_tokens: 0, tokens_estimated: false, api_key_id: null,
    api_key_name: null, user_id: 2, username: "homeassistant", request_id: "r1", client_ip: "10.0.0.5", source: null, detail: null, endpoint: "chat",
    streamed: false, has_content: false, request_content: null, response_content: null, ...fields,
  };
}

const LOGS = [
  row({ id: 1 }),
  row({ id: 2, source: "wyoming", endpoint: "audio.speech", public_model_name: "kokoro", requested_model: "kokoro", streamed: true, detail: SESSION }),
  row({ id: 3, source: "ollama", public_model_name: "qwen3", requested_model: "qwen3" }),
];

/** The page's API as the server answers it; `source` filters like admin_keys.list_logs (v1 = no emulation). */
function stub() {
  const logQueries: URLSearchParams[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
    if (url === "/api/auth/me") return json(admin);
    if (url === "/api/auth/setup-status") return json({ needs_setup: false, database_url_forced: false, database_engine: "sqlite" });
    if (url === "/api/admin/gateway") return json(gateway);
    if (url.startsWith("/api/admin/logs")) {
      const query = new URLSearchParams(url.split("?")[1] ?? "");
      logQueries.push(query);
      const source = query.get("source");
      const items = LOGS.filter((l) => !source || (source === "v1" ? l.source == null : l.source === source));
      return json({ items, total: items.length });
    }
    if (url === "/api/admin/users" || url === "/api/admin/keys" || url === "/api/admin/backends" || url.startsWith("/api/admin/routes")) return json([]);
    return json({ detail: "Not found" }, 404);
  }));
  return logQueries;
}

function renderPage() {
  return render(
    <AuthProvider>
      <MemoryRouter>
        <TooltipProvider>
          <ToastProvider>
            <SecurityAndLogs />
          </ToastProvider>
        </TooltipProvider>
      </MemoryRouter>
    </AuthProvider>,
  );
}

/** The Request Logs tab (API Keys opens first); Radix tabs switch on mousedown. */
async function openLogs() {
  fireEvent.mouseDown(await screen.findByRole("tab", { name: "Request Logs" }), { button: 0 });
}

afterEach(() => vi.unstubAllGlobals());

describe("Logs page", () => {
  it("marks requests from an emulation, and opens a speech reply's sentences although it has no chat content", async () => {
    stub();
    renderPage();
    await openLogs();
    expect(await screen.findByTestId("log-source-2")).toHaveTextContent("via Wyoming");
    expect(screen.getByTestId("log-source-3")).toHaveTextContent("via Ollama");
    expect(screen.queryByTestId("log-source-1")).toBeNull(); // /v1: no badge
    const [plain, speech] = screen.getAllByTestId("log-row");
    expect(within(plain).queryByRole("button", { name: /Show/ })).toBeNull(); // nothing to open
    fireEvent.click(within(speech).getByRole("button", { name: "Show sentences" }));
    const session = await screen.findByTestId("log-session");
    expect(within(session).getAllByTestId("session-segment")).toHaveLength(2);
    expect(session).toHaveTextContent("stopped early because the connection was idle too long");
    expect(screen.queryByTestId("log-drawer")).toBeNull(); // no chat content drawer for it
  });

  it("filters by source, v1 meaning requests that came through no emulation", async () => {
    const queries = stub();
    renderPage();
    await openLogs();
    await screen.findByTestId("log-source-2");
    const filter = screen.getByRole("combobox", { name: "Source filter" });
    fireEvent.keyDown(filter, { key: "Enter" });
    expect(screen.getAllByRole("option").map((o) => o.textContent)).toEqual(["All", "OpenAI API (/v1)", "Ollama emulation", "Wyoming emulation"]);
    fireEvent.click(screen.getByRole("option", { name: "OpenAI API (/v1)" }));
    await waitFor(() => expect(queries.at(-1)?.get("source")).toBe("v1"));
    await waitFor(() => expect(screen.getAllByTestId("log-row")).toHaveLength(1));
    expect(screen.queryByTestId("log-source-2")).toBeNull();
  });
});

describe("<SpeechSessionTable /> stop reasons", () => {
  it("has a sentence for every code the server may store (wyoming_server.STOP_CODES)", () => {
    const source = readFileSync(path.resolve(__dirname, "../../../backend/app/services/emulation/wyoming_server.py"), "utf8");
    const block = /STOP_CODES = frozenset\(\{([\s\S]*?)\}\)/.exec(source)?.[1] ?? "";
    const codes = [...block.matchAll(/"([a-z_]+)"/g)].map((m) => m[1]);
    expect(codes.length).toBeGreaterThan(10);
    for (const code of codes) {
      const { container, unmount } = render(<SpeechSessionTable detail={{ ...SESSION, stopped: code }} />);
      expect(container.textContent, code).not.toContain(`because ${code}`);
      unmount();
    }
  });
});
