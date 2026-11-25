import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RECONNECT_MAX_MS, useRealtimeEvents } from "@/hooks/useRealtimeEvents";

class FakeSocket {
  static OPEN = 1;
  static all: FakeSocket[] = [];
  readyState = 0;
  sent: string[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((m: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  constructor(public url: string) {
    FakeSocket.all.push(this);
  }
  send(text: string) {
    this.sent.push(text);
  }
  close() {
    this.readyState = 3;
  }
  open() {
    this.readyState = 1;
    this.onopen?.();
  }
  deliver(event: object) {
    this.onmessage?.({ data: JSON.stringify(event) });
  }
}

const snapshot = {
  type: "SNAPSHOT",
  backends: [{ id: 1, name: "gpu-node-2", provider_type: "ollama", status: "ONLINE" }],
  active_connections: 1,
  in_flight: [{ request_id: "r1", age_ms: 2_000, events: [{ type: "REQUEST_STARTED", request_id: "r1", model: "llama3" }, { type: "ROUTE_DECISION", request_id: "r1", backend_id: 1 }] }],
};

describe("useRealtimeEvents socket lifecycle", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    FakeSocket.all = [];
    vi.stubGlobal("WebSocket", FakeSocket);
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("keeps the replayed in-flight requests when a replaced socket closes late", () => {
    const { result, rerender } = renderHook(({ url }) => useRealtimeEvents({ url }), { initialProps: { url: "ws://a" } });
    const first = FakeSocket.all[0];
    rerender({ url: "ws://b" }); // the effect is torn down and a new socket opens (as on a StrictMode remount)
    const second = FakeSocket.all[1];
    act(() => {
      second.open();
      second.deliver(snapshot);
    });
    expect(Object.keys(result.current.inFlight)).toEqual(["r1"]);
    act(() => first.onclose?.()); // a late close of the old socket
    expect(result.current.connected).toBe(true);
    expect(Object.keys(result.current.inFlight)).toEqual(["r1"]);
  });

  it("asks for a SNAPSHOT when none arrived shortly after connecting", () => {
    renderHook(() => useRealtimeEvents({ url: "ws://a" }));
    const socket = FakeSocket.all[0];
    act(() => socket.open());
    act(() => void vi.advanceTimersByTime(1_500));
    expect(socket.sent).toEqual(["snapshot"]);
  });

  it("retries a socket that keeps failing at least every RECONNECT_MAX_MS (5 s), never after 15 s", () => {
    expect(RECONNECT_MAX_MS).toBe(5_000);
    renderHook(() => useRealtimeEvents({ url: "ws://a" }));
    for (let attempt = 0; attempt < 8; attempt++) {
      const count = FakeSocket.all.length;
      act(() => FakeSocket.all[count - 1].onclose?.());
      act(() => void vi.advanceTimersByTime(RECONNECT_MAX_MS));
      expect(FakeSocket.all).toHaveLength(count + 1);
    }
  });

  it("does not ask again once the gateway pushed its SNAPSHOT", () => {
    renderHook(() => useRealtimeEvents({ url: "ws://a" }));
    const socket = FakeSocket.all[0];
    act(() => {
      socket.open();
      socket.deliver(snapshot);
    });
    act(() => void vi.advanceTimersByTime(1_500));
    expect(socket.sent).toEqual([]);
  });

  it("reports every handshake the gateway rejected (closed before it opened) and keeps retrying", () => {
    const onHandshakeFailed = vi.fn();
    renderHook(() => useRealtimeEvents({ url: "ws://a", onHandshakeFailed }));
    act(() => FakeSocket.all[0].onclose?.());
    expect(onHandshakeFailed).toHaveBeenCalledTimes(1);
    act(() => void vi.advanceTimersByTime(RECONNECT_MAX_MS));
    act(() => FakeSocket.all[1].onclose?.());
    expect(onHandshakeFailed).toHaveBeenCalledTimes(2);
    act(() => void vi.advanceTimersByTime(RECONNECT_MAX_MS));
    expect(FakeSocket.all).toHaveLength(3);
  });

  it("does not report a drop of a socket that had opened, nor a late close of a replaced one", () => {
    const onHandshakeFailed = vi.fn();
    const { rerender } = renderHook(({ url }) => useRealtimeEvents({ url, onHandshakeFailed }), { initialProps: { url: "ws://a" } });
    const first = FakeSocket.all[0];
    rerender({ url: "ws://b" });
    act(() => first.onclose?.());
    const second = FakeSocket.all[1];
    act(() => second.open());
    act(() => second.onclose?.());
    expect(onHandshakeFailed).not.toHaveBeenCalled();
  });
});
