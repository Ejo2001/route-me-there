import { fireEvent, render as rtlRender, screen, waitFor, type RenderOptions } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { EndpointBanner, quickConnectSnippets } from "@/components/EndpointBanner";
import { ToastProvider } from "@/components/ui/toast";
import { gatewayBaseUrl } from "@/lib/api";

afterEach(() => vi.unstubAllGlobals());

// The banner links to /settings, so it needs a router like it has in the app.
const render = (ui: ReactElement, options?: RenderOptions) => rtlRender(<MemoryRouter>{ui}</MemoryRouter>, options);

const BASE = { public_base_url: null, allow_v1_on_admin_port: true, require_api_keys: true, log_chat_content: false, admin_port: 8443, admin_tls: true, api_port: 8000, api_tls: false, api_enabled: true };

function mockGateway(body: unknown) {
  const fn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url === "/api/admin/gateway" && init?.method === "PUT") return new Response(JSON.stringify({ ...(body as object), ...JSON.parse(String(init.body)), api_paths: ["/v1", "/api/renamed/v1"], endpoint_slug: "renamed" }), { status: 200, headers: { "Content-Type": "application/json" } });
    if (url === "/api/admin/gateway") return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
    return new Response("{}", { status: 404 });
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}

describe("<EndpointBanner />", () => {
  it("shows the endpoint name, copyable base URL, alias and Quick Connect snippets", async () => {
    mockGateway({ ...BASE, api_enabled: false, api_port: null, name: "Homelab AI Gateway", endpoint_slug: "homelab-ai", api_paths: ["/v1", "/api/homelab-ai/v1"], database_engine: "sqlite", database_url_forced: false, updated_at: null });
    render(
      <ToastProvider>
        <EndpointBanner exampleModel="qwen3.8:27b" />
      </ToastProvider>,
    );
    await waitFor(() => expect(screen.getByTestId("endpoint-name")).toHaveTextContent("Homelab AI Gateway"));
    const base = gatewayBaseUrl("/v1");
    expect(base).toBe(`${window.location.origin}/v1`);
    expect(screen.getByTestId("base-url")).toHaveTextContent(base);
    expect(screen.getByText(`${base}/chat/completions`)).toBeInTheDocument();
    expect(screen.getByTestId("alias-url")).toHaveTextContent(`${window.location.origin}/api/homelab-ai/v1`);
    expect(screen.getAllByRole("button", { name: "Copy URL" }).length).toBeGreaterThanOrEqual(3);
    fireEvent.click(screen.getByRole("button", { name: /Quick Connect/ }));
    expect(await screen.findByRole("heading", { name: "Quick Connect" })).toBeInTheDocument();
    expect(screen.getByText(/curl .*\/v1\/chat\/completions/)).toBeInTheDocument();
    fireEvent.mouseDown(screen.getByRole("tab", { name: "Python SDK" }), { button: 0 });
    expect(await screen.findByText(/OpenAI\(base_url=/)).toBeInTheDocument();
    const snippets = quickConnectSnippets("https://rmt.local:8443/v1", "qwen3.8:27b");
    expect(snippets.curl.startsWith("curl -k https://rmt.local:8443/v1/chat/completions")).toBe(true); // self-signed HTTPS -> -k so copy-paste works
    expect(quickConnectSnippets("http://rmt.local:8000/v1", "m").curl.startsWith("curl http://rmt.local:8000/v1/chat/completions")).toBe(true);
    expect(snippets.python).toContain('base_url="https://rmt.local:8443/v1"');
    expect(snippets.javascript).toContain('model: "qwen3.8:27b"');
    expect(snippets.openwebui).toContain("API Base URL:  https://rmt.local:8443/v1");
  });

  it("renames the endpoint inline", async () => {
    const fetchMock = mockGateway({ name: "RMT Gateway", endpoint_slug: null, api_paths: ["/v1"], database_engine: "sqlite", database_url_forced: false, updated_at: null });
    render(
      <ToastProvider>
        <EndpointBanner />
      </ToastProvider>,
    );
    await waitFor(() => expect(screen.getByTestId("endpoint-name")).toHaveTextContent("RMT Gateway"));
    expect(screen.queryByTestId("alias-url")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Rename endpoint" }));
    fireEvent.change(await screen.findByLabelText("Endpoint name"), { target: { value: "Homelab AI Gateway" } });
    fireEvent.change(screen.getByLabelText("Custom alias (optional)"), { target: { value: "renamed" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.getByTestId("endpoint-name")).toHaveTextContent("Homelab AI Gateway"));
    const put = fetchMock.mock.calls.find(([, init]) => init?.method === "PUT");
    expect(JSON.parse(String(put![1]?.body))).toEqual({ name: "Homelab AI Gateway", endpoint_slug: "renamed" });
    expect(screen.getByTestId("alias-url")).toHaveTextContent("/api/renamed/v1");
  });
});


describe("<EndpointBanner /> dual ports", () => {
  it("advertises only the dedicated inference API URL: no admin-port row and no admin tab in Quick Connect", async () => {
    mockGateway({ ...BASE, name: "RMT Gateway", endpoint_slug: "lab", api_paths: ["/v1", "/api/lab/v1"], database_engine: "sqlite", database_url_forced: false, updated_at: null });
    render(
      <ToastProvider>
        <EndpointBanner exampleModel="m" />
      </ToastProvider>,
    );
    await waitFor(() => expect(screen.getByTestId("endpoint-name")).toHaveTextContent("RMT Gateway"));
    const host = window.location.hostname;
    expect(screen.getByTestId("api-url")).toHaveTextContent(`http://${host}:8000/v1`);
    expect(screen.queryByTestId("base-url")).toBeNull();
    expect(screen.queryByText(/Admin port/i)).toBeNull();
    expect(screen.queryByText(`${window.location.origin}/v1`)).toBeNull();
    expect(screen.getByTestId("alias-url")).toHaveTextContent(`http://${host}:8000/api/lab/v1`);
    expect(screen.getByText(/dedicated port :8000/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Quick Connect/ }));
    expect(await screen.findByRole("heading", { name: "Quick Connect" })).toBeInTheDocument();
    // the modal defaults to the inference port and never scrolls horizontally
    expect(screen.getByTestId("snippet-curl")).toHaveClass("overflow-x-hidden");
    expect(screen.getByTestId("snippet-curl")).toHaveTextContent(`curl http://${host}:8000/v1/chat/completions`);
    expect(screen.getAllByRole("button", { name: "Copy" }).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByRole("radio", { name: /Admin port/ })).toBeNull();
    expect(screen.queryByRole("radiogroup", { name: "Endpoint" })).toBeNull();
  });

  it("uses the public base URL override when the admin set one and hides /v1 on the admin port when disabled", async () => {
    mockGateway({ ...BASE, public_base_url: "http://192.168.1.10:8000", allow_v1_on_admin_port: false, require_api_keys: false, name: "RMT Gateway", endpoint_slug: null, api_paths: ["/v1"], database_engine: "sqlite", database_url_forced: false, updated_at: null });
    render(
      <ToastProvider>
        <EndpointBanner />
      </ToastProvider>,
    );
    await waitFor(() => expect(screen.getByTestId("api-url")).toHaveTextContent("http://192.168.1.10:8000/v1"));
    expect(screen.queryByTestId("base-url")).toBeNull();
    expect(screen.getByText(/open access · no API key required/)).toBeInTheDocument();
    expect(screen.getByText(/public URL/)).toBeInTheDocument();
  });
});
