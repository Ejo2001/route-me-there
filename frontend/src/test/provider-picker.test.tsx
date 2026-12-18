import { fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { BackendModal } from "@/components/BackendModal";
import { PROVIDER_GROUPS, PROVIDER_META } from "@/components/ProviderIcon";
import { filterProviders, groupOf, ProviderPicker } from "@/components/ProviderPicker";
import type { ProviderType } from "@/lib/api";
import type { ProviderMatrix } from "@/lib/providers";
import { showCapabilities } from "@/test/backend-modal-helpers";
import fixture from "@/test/fixtures/provider-matrix.json";

const matrix = fixture as unknown as ProviderMatrix;

/** The picker on its own, holding its value like the form does. */
function Picker({ initial = "ollama", onPick = () => {} }: { initial?: ProviderType; onPick?: (p: ProviderType) => void }) {
  const [value, setValue] = useState<ProviderType>(initial);
  return (
    <ProviderPicker
      value={value}
      matrix={matrix}
      onChange={(p) => {
        setValue(p);
        onPick(p);
      }}
    />
  );
}
const trigger = () => screen.getByRole("combobox", { name: "Provider" });
const filter = () => screen.getByRole("combobox", { name: "Filter providers" });
const listbox = () => screen.getByRole("listbox", { name: "Providers" });
/** An option's accessible name: its label element (the icons are its description). */
const nameOf = (option: HTMLElement) => document.getElementById(option.getAttribute("aria-labelledby")!)?.textContent;
const groupNamed = (label: string) => within(listbox()).getAllByRole("group").find((g) => document.getElementById(g.getAttribute("aria-labelledby")!)?.textContent === label)!;

describe("the provider picker", () => {
  it("lists every provider type exactly once, grouped by what the servers do", () => {
    const listed = PROVIDER_GROUPS.flatMap((g) => g.providers);
    expect([...listed].sort()).toEqual((Object.keys(PROVIDER_META) as ProviderType[]).sort());
    expect(new Set(listed).size).toBe(listed.length);
    expect(Object.keys(fixture.providers).sort()).toEqual([...listed].sort()); // the server's matrix knows them all
    // with every group unfolded, every provider is an option exactly once
    render(<Picker />);
    fireEvent.click(trigger());
    for (const g of PROVIDER_GROUPS) if (!groupNamed(g.label).hasAttribute("data-expanded")) fireEvent.click(screen.getByTestId(`provider-group-${g.label}`));
    expect(within(listbox()).getAllByRole("option").map((o) => o.getAttribute("data-testid")?.replace("provider-option-", ""))).toEqual(listed);
  });

  it("shows only the chosen provider when closed", () => {
    render(<Picker initial="piper" />);
    expect(trigger()).toHaveTextContent("Piper (text to speech)");
    expect(trigger()).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("listbox")).toBeNull();
  });

  it("opens with labelled groups, only the chosen provider's group expanded", () => {
    render(<Picker initial="piper" />);
    fireEvent.keyDown(trigger(), { key: "ArrowDown" });
    expect(trigger()).toHaveAttribute("aria-expanded", "true");
    expect(filter()).toHaveFocus();
    const groups = within(listbox()).getAllByRole("group");
    expect(groups.map((g) => document.getElementById(g.getAttribute("aria-labelledby")!)?.textContent)).toEqual(PROVIDER_GROUPS.map((g) => g.label));
    expect(within(groupNamed("Speech")).getAllByRole("option").map(nameOf)).toEqual(["Piper (text to speech)", "whisper.cpp (speech to text)", "Voicebox"]);
    for (const g of PROVIDER_GROUPS.filter((g) => g.label !== "Speech")) expect(within(groupNamed(g.label)).queryAllByRole("option")).toHaveLength(0);
    expect(within(groupNamed("Speech")).getByRole("option", { name: "Piper (text to speech)" })).toHaveAttribute("aria-selected", "true");
    // a click on a heading folds or unfolds its group
    fireEvent.click(screen.getByTestId("provider-group-Cloud APIs"));
    expect(within(groupNamed("Cloud APIs")).getAllByRole("option")).toHaveLength(3);
    fireEvent.click(screen.getByTestId("provider-group-Speech"));
    expect(within(groupNamed("Speech")).queryAllByRole("option")).toHaveLength(0);
  });

  it("puts what each provider can serve on its row, small and muted, as its description", () => {
    render(<Picker initial="anthropic" />);
    fireEvent.click(trigger());
    const claude = screen.getByTestId("provider-option-anthropic");
    expect(within(claude).getByTestId("capability-icons")).toHaveTextContent("💬📝");
    expect(within(claude).getByTestId("capability-icons").className).toContain("opacity-60");
    expect(claude).toHaveAccessibleDescription("Can serve: Chat, Completions");
    // the option's own name stays the provider's name
    expect(screen.getByRole("option", { name: "Anthropic Claude" })).toBe(claude);
  });

  it("filters as you type and opens every group with a match", () => {
    // a name, a type or a group: "speech" is the Speech group, "whisper" one server
    expect(filterProviders("speech").flatMap((g) => g.providers)).toEqual(["piper", "whispercpp", "voicebox"]);
    expect(filterProviders("whisper").flatMap((g) => g.providers)).toEqual(["whispercpp"]);
    expect(filterProviders("cloud").flatMap((g) => g.providers)).toEqual(["openai", "anthropic", "gemini"]);
    expect(groupOf("tei")).toBe("Embeddings & classification");
    render(<Picker />);
    fireEvent.click(trigger());
    fireEvent.change(filter(), { target: { value: "inf" } });
    const shown = within(listbox()).getAllByRole("option").map((o) => o.getAttribute("data-testid"));
    expect(shown).toEqual(["provider-option-tei", "provider-option-infinity"]); // its group opened by itself
    // the highlight moves onto a visible match
    expect(filter()).toHaveAttribute("aria-activedescendant", screen.getByTestId("provider-option-tei").id);
    fireEvent.change(filter(), { target: { value: "zzz" } });
    expect(within(listbox()).queryAllByRole("option")).toHaveLength(0);
    expect(screen.getByRole("status")).toHaveTextContent("No provider matches");
  });

  it("is driven by the keyboard: arrows (into closed groups), Home / End, Enter, Escape, type-ahead", () => {
    const onPick = vi.fn();
    render(<Picker initial="strata" onPick={onPick} />);
    fireEvent.keyDown(trigger(), { key: "Enter" });
    const active = () => document.getElementById(filter().getAttribute("aria-activedescendant")!)?.getAttribute("data-testid");
    expect(active()).toBe("provider-option-strata");
    // Strata is the last of its group: moving down opens "Cloud APIs" and lands on OpenAI
    fireEvent.keyDown(filter(), { key: "ArrowDown" });
    expect(active()).toBe("provider-option-openai");
    expect(groupNamed("Cloud APIs")).toHaveAttribute("data-expanded");
    fireEvent.keyDown(filter(), { key: "End" });
    expect(active()).toBe("provider-option-openai_compat");
    fireEvent.keyDown(filter(), { key: "Home" });
    expect(active()).toBe("provider-option-llamacpp");
    fireEvent.keyDown(filter(), { key: "ArrowUp" }); // stays on the first
    expect(active()).toBe("provider-option-llamacpp");
    fireEvent.keyDown(filter(), { key: "Enter" });
    expect(onPick).toHaveBeenCalledWith("llamacpp");
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(trigger()).toHaveFocus();
    expect(trigger()).toHaveTextContent("llama.cpp");
    // Escape closes without picking
    fireEvent.keyDown(trigger(), { key: "ArrowDown" });
    fireEvent.keyDown(filter(), { key: "Escape" });
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(onPick).toHaveBeenCalledTimes(1);
    // type-ahead: a letter on the closed picker opens it filtered by that letter
    fireEvent.keyDown(trigger(), { key: "w" });
    expect(filter()).toHaveValue("w");
    expect(within(listbox()).getAllByRole("option").map((o) => o.getAttribute("data-testid"))).toEqual(["provider-option-whispercpp"]);
  });

  it("fills in the chosen provider's defaults in the backend form", () => {
    render(<BackendModal open onOpenChange={() => {}} backend={null} onSaved={() => {}} />);
    fireEvent.keyDown(trigger(), { key: "p" });
    fireEvent.click(screen.getByRole("option", { name: "Piper (text to speech)" }));
    expect(trigger()).toHaveTextContent("Piper (text to speech)");
    expect(screen.getByLabelText("Base URL")).toHaveAttribute("placeholder", "e.g. http://localhost:5000");
    expect(screen.getByTestId("provider-hint")).toHaveTextContent("Voices are discovered from /voices");
    showCapabilities();
    expect(screen.getByLabelText("Text to speech")).toBeChecked();
    expect(screen.getByLabelText("Chat")).toBeDisabled();
  });
});
