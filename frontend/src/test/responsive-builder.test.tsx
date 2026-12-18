import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { useRef } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FlowCanvas, PALETTE, PALETTE_KEY, PALETTE_RAIL_QUERY } from "@/components/FlowCanvas";
import { useWidthChange } from "@/hooks/useWidthChange";
import type { Backend } from "@/lib/api";
import { newFlow, newStep, type Flow } from "@/lib/flow";

const backend = (id: number, name: string): Backend => ({
  id, name, provider_type: "llamacpp", base_url: `http://${name}:8080`, health_check_path: "/health", status: "ONLINE", last_latency_ms: 10,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: ["m"], models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "", updated_at: "",
});

/** The window as narrow (`matches` the rail query) or wide; jsdom has no media queries of its own. */
function windowIs(narrow: boolean) {
  vi.spyOn(window, "matchMedia").mockImplementation(
    (query: string) =>
      ({ matches: narrow && query === PALETTE_RAIL_QUERY, media: query, onchange: null, addListener: () => {}, removeListener: () => {}, addEventListener: () => {}, removeEventListener: () => {}, dispatchEvent: () => false }) as MediaQueryList,
  );
}

function renderCanvas(over: { flows?: Flow[]; dirty?: string[]; active?: string | null } = {}) {
  const props = { onChange: vi.fn<(flow: Flow) => void>(), onOpenBuilder: vi.fn() };
  const view = render(
    <FlowCanvas
      flows={over.flows ?? []}
      dirtyKeys={new Set(over.dirty ?? [])}
      activeKey={over.active ?? null}
      backends={[backend(1, "A")]}
      allModels={["m"]}
      savingKey={null}
      onChange={props.onChange}
      onActivate={() => {}}
      onSave={() => {}}
      onDiscard={() => {}}
      onDelete={() => {}}
      onOpenBuilder={props.onOpenBuilder}
    />,
  );
  return { ...props, ...view };
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("building blocks palette beside the canvas", () => {
  it("is a rail of icons on a narrow window, with the same buttons as expanded", () => {
    windowIs(true);
    const { onChange, onOpenBuilder } = renderCanvas();
    const palette = screen.getByTestId("block-palette");
    expect(palette).toHaveAttribute("data-state", "rail");
    // palette and canvas share one row: the canvas takes what the rail leaves
    expect(palette.parentElement!.className).toContain("grid-cols-[auto_minmax(0,1fr)]");
    expect(palette.parentElement!.className).not.toMatch(/\blg:/);
    for (const block of PALETTE) expect(within(palette).getByRole("button", { name: `Add ${block.title}` })).toHaveAttribute("title", expect.stringContaining(block.hint));
    expect(within(palette).queryByText(PALETTE[0].hint)).toBeNull();
    fireEvent.click(within(palette).getByRole("button", { name: "Add Timeout Switch (If Slow ➔ Reroute)" }));
    expect(onChange.mock.calls[0][0]).toMatchObject({ standalone: true, timeout: { seconds: 5, placement: "loose" } });
    fireEvent.click(within(palette).getByRole("button", { name: "Prefer a form? New Routing Rule" }));
    expect(onOpenBuilder).toHaveBeenCalled();
  });

  it("expands and folds again, and the browser remembers the choice", () => {
    windowIs(true);
    const first = renderCanvas();
    const expand = screen.getByRole("button", { name: "Expand building blocks" });
    expect(expand).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(expand);
    expect(screen.getByTestId("block-palette")).toHaveAttribute("data-state", "open");
    expect(screen.getByText(PALETTE[0].hint)).toBeInTheDocument();
    expect(window.localStorage.getItem(PALETTE_KEY)).toBe("open");
    first.unmount();

    renderCanvas(); // still narrow: the choice wins over the width
    expect(screen.getByTestId("block-palette")).toHaveAttribute("data-state", "open");
    fireEvent.click(screen.getByRole("button", { name: "Collapse building blocks" }));
    expect(screen.getByTestId("block-palette")).toHaveAttribute("data-state", "rail");
    expect(window.localStorage.getItem(PALETTE_KEY)).toBe("rail");
  });

  it("starts expanded on a wide window, unless the browser remembers the rail", () => {
    windowIs(false);
    const first = renderCanvas();
    expect(screen.getByTestId("block-palette")).toHaveAttribute("data-state", "open");
    first.unmount();
    window.localStorage.setItem(PALETTE_KEY, "rail");
    renderCanvas();
    expect(screen.getByTestId("block-palette")).toHaveAttribute("data-state", "rail");
  });

  it("follows the width when the browser's storage cannot be read", () => {
    windowIs(true);
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    renderCanvas();
    expect(screen.getByTestId("block-palette")).toHaveAttribute("data-state", "rail");
    fireEvent.click(screen.getByRole("button", { name: "Expand building blocks" }));
    expect(screen.getByTestId("block-palette")).toHaveAttribute("data-state", "open");
  });

  it("the readout's buttons wrap instead of being clipped", () => {
    const draft = newFlow({ key: "d", model: "m", primary: newStep({ key: "p", backend_id: 1, upstream_model: "m" }) });
    renderCanvas({ flows: [draft], dirty: ["d"], active: "d" });
    const save = within(screen.getByTestId("flow-readout")).getByRole("button", { name: /Save rule/ });
    expect(save.parentElement!.className).toContain("flex-wrap");
    expect(save.parentElement!.className).not.toContain("shrink-0");
  });
});

describe("the canvas follows its width", () => {
  type Entry = { callback: ResizeObserverCallback; targets: Element[] };
  let observers: Entry[] = [];
  beforeEach(() => {
    observers = [];
    vi.stubGlobal(
      "ResizeObserver",
      class {
        entry: Entry;
        constructor(callback: ResizeObserverCallback) {
          this.entry = { callback, targets: [] };
          observers.push(this.entry);
        }
        observe(target: Element) {
          this.entry.targets.push(target);
        }
        unobserve() {}
        disconnect() {}
      },
    );
  });
  const resize = (target: Element, width: number, height = 400) =>
    act(() => {
      for (const o of observers.filter((o) => o.targets.includes(target))) o.callback([{ target, contentRect: { width, height } } as unknown as ResizeObserverEntry], {} as ResizeObserver);
    });

  function Probe({ onChange }: { onChange: (width: number) => void }) {
    const ref = useRef<HTMLDivElement>(null);
    useWidthChange(ref, onChange);
    return <div ref={ref} data-testid="probe" />;
  }

  it("reports a settled change of whole-pixel width, never the first size or a height-only change", () => {
    vi.useFakeTimers();
    try {
      const onChange = vi.fn();
      render(<Probe onChange={onChange} />);
      const probe = screen.getByTestId("probe");
      resize(probe, 800);
      resize(probe, 800, 650); // taller only
      resize(probe, 800.3); // the same whole pixels
      act(() => vi.advanceTimersByTime(500));
      expect(onChange).not.toHaveBeenCalled();
      resize(probe, 640);
      resize(probe, 600); // still dragging: one call once it holds still
      act(() => vi.advanceTimersByTime(119));
      expect(onChange).not.toHaveBeenCalled();
      act(() => vi.advanceTimersByTime(1));
      expect(onChange.mock.calls).toEqual([[600]]);
    } finally {
      vi.useRealTimers();
    }
  });

  it("only moves the view: a resize never stores block positions", async () => {
    const flow = newFlow({ key: "f", model: "m", triggerPos: { x: 40, y: 60 }, primary: newStep({ key: "p", backend_id: 1, upstream_model: "m", pos: { x: 400, y: 60 } }) });
    renderCanvas({ flows: [flow] });
    const before = window.localStorage.getItem("rmt-flow-positions");
    const canvas = screen.getByTestId("flow-canvas");
    expect(observers.some((o) => o.targets.includes(canvas))).toBe(true);
    resize(canvas, 1200);
    resize(canvas, 700);
    await act(() => new Promise((done) => setTimeout(done, 200)));
    expect(window.localStorage.getItem("rmt-flow-positions")).toBe(before);
  });
});
