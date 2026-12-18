import { act, fireEvent, render } from "@testing-library/react";
import { Profiler } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const fitBounds = vi.fn(async (..._args: unknown[]) => true);
vi.mock("@xyflow/react", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@xyflow/react")>();
  return { ...actual, useReactFlow: () => ({ ...actual.useReactFlow(), fitBounds }) };
});

const { anonymousCardHeight, apexSlant, ARM_TAG_PAD, ARM_WIRE_PAD, armExtents, armPath, BACKEND_CARD_WIDTH, CAMERA_EASE, CARD_GAP, COL, FIT_BOUNDS, fitPadding, HOP_STRETCH_PER_LANE, INGRESS_CARD_HEIGHT, KIOSK_REFIT_EVERY_MS, KIOSK_SAFE_ZONE, MAX_HOP_STRETCH, MIN_ZOOM, TopologyGraph } = await import("@/components/TopologyGraph");
const { getViewportForBounds } = await import("@xyflow/react");
const { armLift } = await import("@/lib/events");
type InFlightStream = import("@/lib/events").InFlightStream;
type Props = import("@/components/TopologyGraph").TopologyGraphProps;
type Rect = import("@xyflow/react").Rect;
type FitCall = [Rect, { padding: import("@/components/TopologyGraph").FitPadding; duration: number; ease: (t: number) => number }];

const base: Props = {
  backends: [{ id: 1, name: "gpu-node-1", provider_type: "ollama", status: "ONLINE", latency_ms: 12, wol_enabled: false, mac_address: null }],
  modelsByBackend: { 1: ["llama3"] }, totalModels: 1, edges: {}, inFlight: [], now: 5000, activeStreams: 0, rpm: 0,
  totalRequests: 0, totalTokens: 0, requestsByBackend: {}, mode: null, apiKeys: [], keysSeen: {}, users: [], usersSeen: {},
  anonymousRequests: 0, showKeys: false, showUsers: false, userFilter: null, kiosk: true,
};
const second = { ...base.backends[0], id: 2, name: "gpu-node-2" };
const request = (n: number, phase: InFlightStream["phase"]): InFlightStream => ({ requestId: `r${n}`, backendId: phase === "response" ? 1 : null, backendIds: [1], model: "llama3", upstreamModel: "llama3", phase, routingMode: "primary", apiKeyId: null, apiKeyName: null, userId: null, username: null, anonymous: true, startedAt: 1000, lastActivity: 1000 });
const tenQueued = Array.from({ length: 10 }, (_, i) => request(i, "request"));
/** Enough queued requests to slide the columns out by the full MAX_HOP_STRETCH. */
const fullQueued = Array.from({ length: Math.ceil(MAX_HOP_STRETCH / HOP_STRETCH_PER_LANE) + 1 }, (_, i) => request(i, "request"));
/** The kiosk's fit padding on the 900px test canvas: 18% at the sides, the full safe zones above and below. */
const KIOSK_PADDING = { x: 0.18, top: "130px", bottom: "150px" };

/** Every ResizeObserver created while rendering; `resizeCanvas()` notifies the one watching the topology's canvas. */
type Observer = { callback: ResizeObserverCallback; targets: Element[]; observed: Element[]; disconnected: boolean };
let observers: Observer[] = [];
class CapturingResizeObserver {
  private entry: Observer;
  constructor(callback: ResizeObserverCallback) {
    this.entry = { callback, targets: [], observed: [], disconnected: false };
    observers.push(this.entry);
  }
  observe(target: Element) {
    this.entry.targets.push(target);
    this.entry.observed.push(target);
  }
  unobserve() {}
  disconnect() {
    this.entry.targets = [];
    this.entry.disconnected = true;
  }
}
const isCanvas = (t: Element) => t.classList.contains("rflow-canvas");
const resizeCanvas = () => {
  for (const o of observers) if (o.targets.some(isCanvas)) o.callback([], o as unknown as ResizeObserver);
};
/** The canvas observer reporting a content box (what a browser sends). */
const reportCanvas = (width: number, height: number) => {
  for (const o of observers) if (o.targets.some(isCanvas)) o.callback([{ contentRect: { width, height } } as unknown as ResizeObserverEntry], o as unknown as ResizeObserver);
};
const raf = vi.fn((cb: FrameRequestCallback) => setTimeout(() => cb(0), 0) as unknown as number);
/** jsdom lays nothing out: give every element a canvas size (0 = no size, the camera must not fit). */
const sized = (width = 1600, height = 900) => ({
  width: vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(width),
  height: vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(height),
});
const settle = () => act(async () => void vi.advanceTimersByTime(100));
const calls = () => fitBounds.mock.calls as unknown as FitCall[];

describe("topology camera (dashboard and kiosk)", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    raf.mockClear();
    vi.stubGlobal("requestAnimationFrame", raf);
    vi.stubGlobal("cancelAnimationFrame", (id: number) => clearTimeout(id));
    vi.stubGlobal("ResizeObserver", CapturingResizeObserver);
    observers = [];
    fitBounds.mockClear();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("moves with ease-out, so a retargeted move gets going at once", () => {
    expect(CAMERA_EASE(0)).toBe(0);
    expect(CAMERA_EASE(1)).toBe(1);
    // an eighth into the move it is already a third of the way (React Flow's ease-in-out: < 1%)
    expect(CAMERA_EASE(0.125)).toBeGreaterThan(0.3);
  });

  it("opens framed: the first fit is instant, with the kiosk's padding around the exact frame of all three columns", async () => {
    sized();
    render(<TopologyGraph {...base} />);
    await settle();
    expect(fitBounds).toHaveBeenCalledTimes(1);
    const [rect, options] = calls()[0];
    expect(options).toMatchObject({ padding: KIOSK_PADDING, duration: 0 });
    // the safe zones are padding only: the frame itself is the exact content, not grown by them
    expect(rect.x).toBe(COL.clients);
    expect(rect.x + rect.width).toBe(COL.backends + BACKEND_CARD_WIDTH);
    // the client column (both titles wrap onto two lines: 344 + 40 + 142) is taller than the 520px server card
    // centred on it, so it is the frame's height, edge to edge
    const column = INGRESS_CARD_HEIGHT + CARD_GAP + anonymousCardHeight(false);
    expect(column).toBeGreaterThan(520);
    expect(rect).toMatchObject({ y: 0, height: column });
  });

  it("moves to the new frame over 800 ms when what it shows changes, and re-frames every 10 s", async () => {
    expect(FIT_BOUNDS).toEqual({ padding: 0.18, duration: 800 });
    expect(KIOSK_REFIT_EVERY_MS).toBe(10_000);
    sized();
    const { rerender } = render(<TopologyGraph {...base} />);
    await settle();
    fitBounds.mockClear();
    rerender(<TopologyGraph {...base} backends={[...base.backends, second]} />);
    await settle();
    expect(fitBounds).toHaveBeenCalledTimes(1);
    expect(calls()[0][1]).toEqual({ padding: KIOSK_PADDING, duration: 800, ease: CAMERA_EASE });
    fitBounds.mockClear();
    await act(async () => void vi.advanceTimersByTime(KIOSK_REFIT_EVERY_MS));
    expect(fitBounds).toHaveBeenCalledTimes(1);
  });

  it("never restarts the camera on a timer tick that leaves the frame as it is", async () => {
    sized();
    const streaming = [request(1, "response")];
    const { rerender } = render(<TopologyGraph {...base} inFlight={streaming} activeStreams={1} />);
    await settle();
    fitBounds.mockClear();
    for (const now of [5100, 5200, 5300, 5400]) {
      rerender(<TopologyGraph {...base} inFlight={streaming} activeStreams={1} now={now} />);
      await settle();
    }
    expect(fitBounds).not.toHaveBeenCalled();
  });

  it("frames the arcs and cable tags of the requests in flight too", async () => {
    sized();
    const { rerender } = render(<TopologyGraph {...base} maxLanes={10} />);
    await settle();
    const idle = calls().at(-1)![0];
    rerender(<TopologyGraph {...base} maxLanes={10} inFlight={fullQueued} />);
    await settle();
    const busy = calls().at(-1)![0];
    // ten queued requests bow up above every card
    expect(busy.y).toBeLessThan(idle.y);
    expect(busy.height).toBeGreaterThan(idle.height);
    // the columns slid out under the bundle and the camera follows them, the server card's right edge included
    expect(busy.x).toBe(COL.clients - MAX_HOP_STRETCH);
    expect(busy.x + busy.width).toBe(COL.backends + MAX_HOP_STRETCH + BACKEND_CARD_WIDTH);
    expect(busy.width).toBeGreaterThan(idle.width);
  });

  it("settles after mounting: no further commits while nothing changes", async () => {
    sized();
    let commits = 0;
    render(
      <Profiler id="topology" onRender={() => void commits++}>
        <TopologyGraph {...base} />
      </Profiler>,
    );
    await settle();
    const settled = commits;
    await act(async () => void vi.advanceTimersByTime(3_000));
    expect(commits).toBe(settled);
  });

  it("frames a fresh mount's first burst on its first move: the frame and the arcs come from the same render", async () => {
    sized();
    // a camera frame that runs before React Flow's copy of the nodes caught up with the new layout
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      cb(0);
      return 0;
    });
    const { rerender } = render(<TopologyGraph {...base} maxLanes={10} />);
    await settle();
    const idle = calls().at(-1)![0];
    fitBounds.mockClear();
    rerender(<TopologyGraph {...base} maxLanes={10} inFlight={tenQueued} />);
    await settle();
    // one move, straight to the final frame: never first to the arcs around the previous layout
    expect(fitBounds).toHaveBeenCalledTimes(1);
    expect(calls()[0][0].y).toBeLessThan(idle.y);
  });

  it("watches the canvas with one ResizeObserver for its whole life and disconnects it on unmount", async () => {
    sized();
    const { rerender, unmount } = render(<TopologyGraph {...base} />);
    await settle();
    rerender(<TopologyGraph {...base} backends={[...base.backends, second]} />);
    rerender(<TopologyGraph {...base} backends={[...base.backends, second]} inFlight={tenQueued} />);
    await settle();
    const canvas = observers.filter((o) => o.observed.some(isCanvas));
    expect(canvas).toHaveLength(1);
    expect(canvas[0].disconnected).toBe(false);
    unmount();
    expect(canvas[0].disconnected).toBe(true);
  });

  it("schedules nothing for a ResizeObserver report of the same canvas size", async () => {
    const size = sized();
    render(<TopologyGraph {...base} />);
    await settle();
    act(() => reportCanvas(1600, 900));
    await settle();
    raf.mockClear();
    fitBounds.mockClear();
    act(() => reportCanvas(1600.2, 899.8)); // the same size in whole pixels
    expect(raf).not.toHaveBeenCalled();
    size.width.mockReturnValue(1200);
    act(() => reportCanvas(1200, 900));
    expect(raf).toHaveBeenCalledTimes(1);
    await settle();
    expect(fitBounds).toHaveBeenCalledTimes(1);
    expect(calls()[0][1]).toMatchObject({ duration: 0 });
  });

  it("follows a resized canvas at once, without an animation lagging behind", async () => {
    const size = sized();
    render(<TopologyGraph {...base} />);
    await settle();
    fitBounds.mockClear();
    size.width.mockReturnValue(1200);
    act(() => resizeCanvas());
    await settle();
    expect(fitBounds).toHaveBeenCalledTimes(1);
    expect(calls()[0][1]).toMatchObject({ padding: KIOSK_PADDING, duration: 0 });
    // the same size again is no new target
    fitBounds.mockClear();
    act(() => resizeCanvas());
    await settle();
    expect(fitBounds).not.toHaveBeenCalled();
  });

  it("never fits a canvas without a size", async () => {
    const { rerender } = render(<TopologyGraph {...base} />);
    await settle();
    rerender(<TopologyGraph {...base} backends={[...base.backends, second]} />);
    await settle();
    act(() => resizeCanvas());
    await settle();
    expect(fitBounds).not.toHaveBeenCalled();
  });

  it("keeps the zoom it has when Auto-Fit is off; the first fit and resizes still frame it", async () => {
    const size = sized();
    const { rerender } = render(<TopologyGraph {...base} autoFit={false} />);
    await settle();
    expect(fitBounds).toHaveBeenCalledTimes(1);
    fitBounds.mockClear();
    rerender(<TopologyGraph {...base} autoFit={false} backends={[...base.backends, second]} />);
    await act(async () => void vi.advanceTimersByTime(KIOSK_REFIT_EVERY_MS * 3));
    expect(fitBounds).not.toHaveBeenCalled();
    size.height.mockReturnValue(700);
    act(() => resizeCanvas());
    await settle();
    expect(fitBounds).toHaveBeenCalledTimes(1);
    expect(calls()[0][1]).toMatchObject({ duration: 0 });
  });

  it("drives the dashboard with the same camera, and its fit button frames everything again", async () => {
    sized();
    const { rerender, getByLabelText } = render(<TopologyGraph {...base} kiosk={false} />);
    await settle();
    // nothing lies over the dashboard's canvas: the plain ratio, no safe zones
    expect(calls()[0][1]).toMatchObject({ padding: 0.18, duration: 0 });
    fitBounds.mockClear();
    rerender(<TopologyGraph {...base} kiosk={false} backends={[...base.backends, second]} />);
    await settle();
    expect(fitBounds).toHaveBeenCalledTimes(1);
    expect(calls()[0][1]).toEqual({ padding: 0.18, duration: 800, ease: CAMERA_EASE });
    // no periodic refit outside the kiosk
    fitBounds.mockClear();
    await act(async () => void vi.advanceTimersByTime(KIOSK_REFIT_EVERY_MS * 2));
    expect(fitBounds).not.toHaveBeenCalled();
    fireEvent.click(getByLabelText("Fit view"));
    await settle();
    expect(fitBounds).toHaveBeenCalledTimes(1);
  });
});

describe("kiosk safe zones: the camera keeps the graph clear of the overlays", () => {
  it("pads the kiosk's fit by its safe zones in screen px, the dashboard by the plain ratio", () => {
    expect(KIOSK_SAFE_ZONE).toEqual({ top: 130, bottom: 150 });
    expect(fitPadding(false, 1080)).toBe(FIT_BOUNDS.padding);
    expect(fitPadding(true, 1080)).toEqual({ x: FIT_BOUNDS.padding, top: "130px", bottom: "150px" });
    // a short window: each zone takes at most a fifth of the canvas height
    expect(fitPadding(true, 500)).toEqual({ x: FIT_BOUNDS.padding, top: "100px", bottom: "100px" });
  });

  it("keeps every card, arc and tag out of the clock and the stats bar at any zoom (React Flow's own fit)", () => {
    for (const [width, height] of [[1920, 1080], [1280, 720]]) {
      for (const servers of [3, 10]) {
        // the full 1500px stretch and every server row with its arcs: the tall frames that slid under the overlays
        const frame = { x: COL.clients - MAX_HOP_STRETCH, y: -300, width: COL.backends + BACKEND_CARD_WIDTH - COL.clients + 2 * MAX_HOP_STRETCH, height: (servers - 1) * 560 + 820 };
        const { y, zoom } = getViewportForBounds(frame, width, height, MIN_ZOOM, 2.5, fitPadding(true, height));
        const top = y + frame.y * zoom;
        const bottom = y + (frame.y + frame.height) * zoom;
        expect(top).toBeGreaterThanOrEqual(KIOSK_SAFE_ZONE.top - 1); // the clock and toolbar end ~116px down
        expect(height - bottom).toBeGreaterThan(102); // the stats bar is ~102px tall
      }
    }
  });
});

describe("armExtents", () => {
  it("grows the frame above and below the nodes by the outermost lane's lift plus its cable tag (or bare wire pad)", () => {
    const rects = { a: { x: 0, y: 0, width: 200, height: 100 }, b: { x: 600, y: 0, width: 200, height: 100 } };
    const rectOf = (id: string) => rects[id as "a" | "b"];
    const tagged = armExtents([{ source: "a", target: "b", lift: armLift(0), showTags: true }, { source: "a", target: "b", lift: armLift(3), showTags: true }], rectOf)!;
    const reach = armLift(3) + ARM_TAG_PAD;
    expect(tagged.x).toBe(0);
    expect(tagged.width).toBe(800);
    expect(tagged.y).toBeCloseTo(50 - reach, 6);
    expect(tagged.height).toBeCloseTo(2 * reach, 6);
    // bare wires carry no tag: only the chevrons' pad
    const bare = armExtents([{ source: "a", target: "b", lift: armLift(3) }], rectOf)!;
    expect(bare.y).toBeCloseTo(50 - armLift(3) - ARM_WIRE_PAD, 6);
  });

  it("frames the wider lanes a sloped hop gets while its tags are shown, as tight as the curve is drawn", () => {
    const rects = { a: { x: 0, y: 0, width: 200, height: 100 }, b: { x: 420, y: 220, width: 200, height: 100 } };
    const rectOf = (id: string) => rects[id as "a" | "b"];
    const bare = armExtents([{ source: "a", target: "b", lift: armLift(3) }], rectOf)!;
    const tagged = armExtents([{ source: "a", target: "b", lift: armLift(3), showTags: true }], rectOf)!;
    const lift = armLift(3) * apexSlant(200, 50, 420, 270);
    // the apex of the request arc sits `lift` above the midpoint of the sloped baseline, not above its higher end
    const apex = armPath(200, 50, 420, 270, -lift).midY;
    expect(tagged).toMatchObject({ x: 0, width: 620 });
    expect(tagged.y).toBeLessThanOrEqual(apex - ARM_TAG_PAD + 0.5);
    expect(tagged.y).toBeGreaterThan(50 - lift - ARM_TAG_PAD);
    expect(tagged.height).toBeGreaterThan(bare.height);
  });

  it("frames a queued request above the baseline only, and a response's faint trace with a bare-wire pad", () => {
    const rects = { a: { x: 0, y: 0, width: 200, height: 100 }, b: { x: 600, y: 0, width: 200, height: 100 } };
    const rectOf = (id: string) => rects[id as "a" | "b"];
    const queued = armExtents([{ source: "a", target: "b", lift: 100, showTags: true, phase: "request" }], rectOf)!;
    expect(queued.y).toBeCloseTo(50 - 100 - ARM_TAG_PAD, 6);
    expect(queued.y + queued.height).toBeCloseTo(50, 6);
    const answering = armExtents([{ source: "a", target: "b", lift: 100, showTags: true, phase: "response" }], rectOf)!;
    expect(answering.y).toBeCloseTo(50 - 100 - ARM_WIRE_PAD, 6);
    expect(answering.y + answering.height).toBeCloseTo(50 + 100 + ARM_TAG_PAD, 6);
  });

  it("ignores arms whose nodes are not laid out", () => {
    expect(armExtents([{ source: "a", target: "gone", lift: 60 }], () => undefined)).toBeNull();
  });
});
