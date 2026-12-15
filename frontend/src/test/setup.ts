import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach, beforeEach } from "vitest";
import { primeProviderMatrix, type ProviderMatrix } from "@/lib/providers";
// The server's capability matrix, written by backend/tests/test_provider_matrix.py (which fails when it drifts).
import providerMatrix from "@/test/fixtures/provider-matrix.json";

// Components read the matrix from GET /api/admin/backends/providers once per page load; tests start with it loaded,
// so their fetch stubs never see that request.
beforeEach(() => primeProviderMatrix(providerMatrix as ProviderMatrix));

afterEach(() => {
  cleanup();
  try {
    window.localStorage.clear();
  } catch {
    /* ignore */
  }
});

class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
if (!("ResizeObserver" in globalThis)) {
  (globalThis as unknown as { ResizeObserver: typeof ResizeObserverStub }).ResizeObserver = ResizeObserverStub;
}
if (!window.matchMedia) {
  window.matchMedia = (query: string) =>
    ({
      matches: false,
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    }) as MediaQueryList;
}

// Radix Select (the provider picker) asks for pointer capture and scrolls the chosen option into view; jsdom has neither.
if (!Element.prototype.hasPointerCapture) Element.prototype.hasPointerCapture = () => false;
if (!Element.prototype.releasePointerCapture) Element.prototype.releasePointerCapture = () => {};
if (!Element.prototype.scrollIntoView) Element.prototype.scrollIntoView = () => {};
