/* The capability matrix, read from the server (GET /api/admin/backends/providers, app/db/provider_matrix.py): per
 * provider type what may be ticked, what a new server starts with, what a server without stored capabilities is sent,
 * and why the rest is not offered. The UI keeps no copy of its own, so it can never disagree with the server's
 * validation: one request per page load, shared by every component through `useProviderMatrix`. */
import { useEffect, useSyncExternalStore } from "react";
import { api, type Capability, type ProviderType } from "@/lib/api";

export interface ProviderSupport {
  /** May be ticked (new saves are checked against it). */
  allowed: Capability[];
  /** Ticked for a new server of this type. */
  default: Capability[];
  /** What a server with no stored capabilities (NULL) is sent. */
  implicit: Capability[];
  /** Why a capability is not offered, for every capability outside `allowed`. */
  reasons: Partial<Record<Capability, string>>;
  source: string;
  checked: string;
}

export interface ProviderMatrix {
  capabilities: Capability[];
  providers: Partial<Record<ProviderType, ProviderSupport>>;
}

let matrix: ProviderMatrix | null = null;
let loading: Promise<ProviderMatrix | null> | null = null;
const listeners = new Set<() => void>();

function publish(next: ProviderMatrix | null): void {
  matrix = next;
  listeners.forEach((listener) => listener());
}

/** Set the matrix without asking the server (tests, or a caller that already has it). */
export function primeProviderMatrix(next: ProviderMatrix | null): void {
  loading = null;
  publish(next);
}

/** Load the matrix once; a failed load is retried by the next caller. */
export function loadProviderMatrix(): Promise<ProviderMatrix | null> {
  if (matrix) return Promise.resolve(matrix);
  if (!loading) {
    loading = api.backends
      .providers()
      .then((loaded) => {
        publish(loaded);
        return loaded;
      })
      .catch(() => {
        loading = null;
        return null;
      });
  }
  return loading;
}

/** The matrix, or null until it has arrived (callers then offer everything and let the server decide). */
export function useProviderMatrix(): ProviderMatrix | null {
  const current = useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => matrix,
  );
  useEffect(() => {
    if (!current) void loadProviderMatrix();
  }, [current]);
  return current;
}

export function providerSupport(matrix: ProviderMatrix | null, provider: ProviderType): ProviderSupport | null {
  return matrix?.providers[provider] ?? null;
}
