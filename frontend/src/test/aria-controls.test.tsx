import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { BackendModal } from "@/components/BackendModal";
import { ModelCombobox } from "@/components/ModelCombobox";
import { ProviderPicker } from "@/components/ProviderPicker";
import type { ProviderType } from "@/lib/api";
import type { ProviderMatrix } from "@/lib/providers";
import { danglingAriaControls } from "@/test/aria";
import { showCapabilities } from "@/test/backend-modal-helpers";
import fixture from "@/test/fixtures/provider-matrix.json";

// A control's aria-controls only ever names an element that is there: a disclosure, combobox or tab names its panel
// while the panel is rendered (assistive technology follows the reference; a missing one is an error). The Navbar's
// menu button and the strict-mode banner's Details are checked where they are tested (Navbar.test,
// strict-mode-banner.test).

function Picker() {
  const [value, setValue] = useState<ProviderType>("ollama");
  return <ProviderPicker value={value} matrix={fixture as unknown as ProviderMatrix} onChange={setValue} />;
}

describe("aria-controls never names a missing element", () => {
  it("in the model combobox, closed and open", () => {
    render(<ModelCombobox value="" onChange={() => {}} options={["llama3", "qwen3"]} aria-label="Requested model" />);
    const input = screen.getByRole("combobox", { name: "Requested model" });
    expect(input).not.toHaveAttribute("aria-controls");
    fireEvent.focus(input);
    expect(input).toHaveAttribute("aria-controls");
    expect(danglingAriaControls()).toEqual([]);
  });

  it("in the provider picker, closed and open", () => {
    render(<Picker />);
    const trigger = screen.getByRole("combobox", { name: "Provider" });
    expect(danglingAriaControls()).toEqual([]);
    fireEvent.click(trigger);
    expect(trigger).toHaveAttribute("aria-controls");
    expect(danglingAriaControls()).toEqual([]);
  });

  it("in the backend dialog: its tabs, the Wake-on-LAN advanced settings and the custom models", () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 404 })));
    render(<BackendModal open onOpenChange={() => {}} backend={null} onSaved={() => {}} />);
    expect(danglingAriaControls()).toEqual([]);
    fireEvent.click(screen.getByRole("switch", { name: /Wake-on-LAN/ }));
    expect(danglingAriaControls()).toEqual([]); // advanced settings folded
    fireEvent.click(screen.getByRole("button", { name: /Advanced/ }));
    expect(danglingAriaControls()).toEqual([]);
    showCapabilities();
    expect(danglingAriaControls()).toEqual([]); // custom models folded
    vi.unstubAllGlobals();
  });
});
