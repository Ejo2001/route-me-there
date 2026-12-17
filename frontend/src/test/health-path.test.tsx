import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { BackendModal, healthPathWasSet } from "@/components/BackendModal";
import type { Backend } from "@/lib/api";
import { SLOW_TEST } from "@/test/timeouts";

const ollama: Backend = {
  id: 7, name: "ollama-box", provider_type: "ollama", base_url: "http://10.0.0.5:11434", health_check_path: "/api/tags", status: "ONLINE", last_latency_ms: 3,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: [], models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "", updated_at: "",
};
const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });

/** Saves echo what was sent; test-config (Test Connection, the Models section) answers online. Returns every request. */
function stub() {
  const sent: Array<{ url: string; body: Record<string, unknown> }> = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const body = JSON.parse(String(init?.body ?? "{}"));
      sent.push({ url: String(input), body });
      return String(input).endsWith("/test-config") ? json({ ok: true, status: "ONLINE", latency_ms: 1, detail: "Connected", discovered_models: [] }) : json({ ...ollama, ...body });
    }),
  );
  return { saves: () => sent.filter((r) => !r.url.endsWith("/test-config")), probes: () => sent.filter((r) => r.url.endsWith("/test-config")) };
}
const field = () => screen.getByLabelText("Health check path") as HTMLInputElement;

afterEach(() => vi.unstubAllGlobals());

describe("health check path: the lock", () => {
  // slow: the whole backend dialog's first render in this file, through a save (see timeouts.ts)
  it("unlocks for a path of your own, which is saved with the custom flag", async () => {
    const { saves, probes } = stub();
    const onSaved = vi.fn();
    render(<BackendModal open onOpenChange={() => {}} backend={ollama} onSaved={onSaved} />);
    expect(field()).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Unlock health check path" }));
    await act(() => new Promise((r) => setTimeout(r, 5)));
    expect(field()).not.toBeDisabled();
    expect(field()).toHaveFocus();
    fireEvent.change(field(), { target: { value: "/api/version" } });
    fireEvent.click(screen.getByRole("button", { name: "Test Connection" }));
    await waitFor(() => expect(probes()).toHaveLength(1));
    expect(probes()[0].body).toMatchObject({ health_check_path: "/api/version", health_check_path_custom: true });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(saves()[0].body).toMatchObject({ health_check_path: "/api/version", health_check_path_custom: true });
  }, SLOW_TEST);

  it("resets to the provider default and locks again, clearing the flag", async () => {
    const { saves } = stub();
    const onSaved = vi.fn();
    render(<BackendModal open onOpenChange={() => {}} backend={{ ...ollama, health_check_path: "/api/version", health_check_path_custom: true }} onSaved={onSaved} />);
    expect(field()).not.toBeDisabled(); // saved as a path of its own: opens unlocked
    expect(field()).toHaveValue("/api/version");
    fireEvent.click(screen.getByRole("button", { name: "Reset to provider default" }));
    expect(field()).toBeDisabled();
    expect(field()).toHaveValue("/api/tags");
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(saves()[0].body).toMatchObject({ health_check_path: "/api/tags", health_check_path_custom: false });
  });

  it("treats an unlocked field left empty as the provider default", async () => {
    const { saves } = stub();
    const onSaved = vi.fn();
    render(<BackendModal open onOpenChange={() => {}} backend={{ ...ollama, provider_type: "llamacpp", health_check_path: "/health" }} onSaved={onSaved} />);
    fireEvent.click(screen.getByRole("button", { name: "Unlock health check path" }));
    fireEvent.change(field(), { target: { value: "  " } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(saves()[0].body).toMatchObject({ health_check_path: "/health", health_check_path_custom: false });
  });

  it("shows an upgraded server what it is really probed at, and saves nothing that would change it", async () => {
    // a path stored before the flag existed: Ollama and Gemini ignored it, the other providers probe it
    expect(healthPathWasSet({ provider_type: "ollama", health_check_path: "/v1/models" })).toBe(false);
    expect(healthPathWasSet({ provider_type: "gemini", health_check_path: "/v1/models" })).toBe(false);
    expect(healthPathWasSet({ provider_type: "llamacpp", health_check_path: "/v1/models" })).toBe(true);
    expect(healthPathWasSet({ provider_type: "llamacpp", health_check_path: "/health" })).toBe(false);
    expect(healthPathWasSet({ provider_type: "openai_compat", health_check_path: "/anything" })).toBe(false); // always editable
    expect(healthPathWasSet({ provider_type: "ollama", health_check_path: "/x", health_check_path_custom: true })).toBe(true);

    const { saves } = stub();
    const onSaved = vi.fn();
    render(<BackendModal open onOpenChange={() => {}} backend={{ ...ollama, health_check_path: "/v1/models" }} onSaved={onSaved} />);
    expect(field()).toBeDisabled();
    expect(field()).toHaveValue("/api/tags"); // what is probed, not the old value that never was
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "renamed" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(saves()[0].body).toMatchObject({ health_check_path: "/api/tags", health_check_path_custom: false });
  });

  it("has no lock for the Custom provider: its path is always its own", () => {
    stub();
    render(<BackendModal open onOpenChange={() => {}} backend={{ ...ollama, provider_type: "openai_compat", health_check_path: "/v1/models" }} onSaved={() => {}} />);
    expect(field()).not.toBeDisabled();
    expect(screen.queryByRole("button", { name: "Unlock health check path" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Reset to provider default" })).toBeNull();
  });
});
