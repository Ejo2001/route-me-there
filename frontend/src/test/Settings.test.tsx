import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import Settings from "@/pages/Settings";
import { ToastProvider } from "@/components/ui/toast";

const SETTINGS = {
  name: "RMT Gateway", endpoint_slug: null, api_paths: ["/v1"], public_base_url: null, allow_v1_on_admin_port: true, require_api_keys: true, emulate_requested_model: true, log_chat_content: false,
  admin_port: 8443, admin_tls: true, api_port: 8000, api_tls: false, api_enabled: true, database_engine: "sqlite", database_url_forced: false, updated_at: null,
};

afterEach(() => vi.unstubAllGlobals());

describe("<Settings />", () => {
  it("shows both listeners and saves auth / privacy toggles and identity fields live", async () => {
    let current = { ...SETTINGS };
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === "/api/admin/gateway" && init?.method === "PUT") {
        current = { ...current, ...JSON.parse(String(init.body)) };
        if (current.endpoint_slug === "") current.endpoint_slug = null;
        if (current.public_base_url === "") current.public_base_url = null;
        return new Response(JSON.stringify(current), { status: 200, headers: { "Content-Type": "application/json" } });
      }
      return new Response(JSON.stringify(current), { status: 200, headers: { "Content-Type": "application/json" } });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(
      <MemoryRouter>
        <ToastProvider>
          <Settings />
        </ToastProvider>
      </MemoryRouter>,
    );
    await screen.findByRole("heading", { name: "Server settings" });
    expect(screen.getByTestId("api-port-url")).toHaveTextContent(`http://${window.location.hostname}:8000/v1`);
    expect(screen.getByText(/Serves ONLY \/v1/)).toBeInTheDocument();

    // privacy: OFF by default, explicit opt-in
    const logging = screen.getByRole("switch", { name: "Log chat prompts & responses" });
    expect(logging).toHaveAttribute("aria-checked", "false");
    fireEvent.click(logging);
    await waitFor(() => expect(current.log_chat_content).toBe(true));
    // every save reports to the one status line in the header
    await waitFor(() => expect(screen.getByTestId("save-status")).toHaveTextContent("Chat content logging enabled"));
    // the confusing marketing pills are gone
    for (const pill of ["zero telemetry", "no phone-home", "no LiteLLM", /database: sqlite/]) expect(screen.queryByText(pill)).toBeNull();
    expect(await screen.findByText(/written to the database in clear text/)).toBeInTheDocument();

    // authentication mode
    fireEvent.click(screen.getByRole("switch", { name: "Require API keys for /v1 requests" }));
    await waitFor(() => expect(current.require_api_keys).toBe(false));
    expect(await screen.findByRole("note")).toHaveTextContent("Open access");

    // model name emulation: ON by default, can be switched off
    const emulate = screen.getByRole("switch", { name: "Emulate requested model name in API responses" });
    expect(emulate).toHaveAttribute("aria-checked", "true");
    fireEvent.click(emulate);
    await waitFor(() => expect(current.emulate_requested_model).toBe(false));
    await waitFor(() => expect(screen.getByTestId("save-status")).toHaveTextContent("Responses report the upstream model name"));

    // /v1 on the admin port
    fireEvent.click(screen.getByRole("switch", { name: "Allow /v1 on the admin port" }));
    await waitFor(() => expect(current.allow_v1_on_admin_port).toBe(false));

    // identity & network
    fireEvent.change(screen.getByLabelText("Gateway name"), { target: { value: "Homelab AI" } });
    fireEvent.change(screen.getByLabelText("Custom endpoint slug (optional)"), { target: { value: "lab" } });
    fireEvent.change(screen.getByLabelText("Public base URL override (optional)"), { target: { value: "http://192.168.1.10:8000" } });
    fireEvent.click(screen.getByRole("button", { name: /Save identity & network/ }));
    await waitFor(() => expect(current.name).toBe("Homelab AI"));
    await waitFor(() => expect(screen.getByTestId("save-status")).toHaveTextContent("Gateway identity & network saved"));
    const put = fetchMock.mock.calls.filter(([, init]) => init?.method === "PUT").at(-1)!;
    expect(JSON.parse(String(put[1]?.body))).toEqual({ name: "Homelab AI", endpoint_slug: "lab", public_base_url: "http://192.168.1.10:8000" });
  });
});
