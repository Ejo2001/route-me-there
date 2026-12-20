import type { Emulation } from "@/lib/api";

/** An emulation card as GET /api/admin/emulations returns it (Ollama, off, defaults). */
export const off = { kind: "ollama", replica: "rmt-a", state: "off", address: null, port: null, error: null, since: 1, active_connections: 0, last_rejected: null } as const;

export function card(overrides: Partial<Emulation> = {}): Emulation {
  return {
    kind: "ollama", label: "Ollama API", enabled: false, bind_host: "0.0.0.0", port: 11434, default_port: 11434, allow_cidrs: [], auth_mode: "api_key",
    auth_modes: ["api_key", "none"], acting_kind: null, acting_user_id: null, acting_api_key_id: null, acting_name: null, acting_unrestricted: false,
    identity_missing: false, options: { v: 1, max_connections: 32, max_connections_per_address: 8, max_body_mb: 20 }, status: [{ ...off }], updated_at: null, ...overrides,
  };
}

