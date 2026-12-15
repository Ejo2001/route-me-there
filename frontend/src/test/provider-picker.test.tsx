import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { BackendModal } from "@/components/BackendModal";
import { PROVIDER_GROUPS, PROVIDER_META } from "@/components/ProviderIcon";
import type { ProviderType } from "@/lib/api";
import { showCapabilities } from "@/test/backend-modal-helpers";
import fixture from "@/test/fixtures/provider-matrix.json";

function openPicker() {
  render(<BackendModal open onOpenChange={() => {}} backend={null} onSaved={() => {}} />);
  const trigger = screen.getByRole("combobox", { name: "Provider" });
  fireEvent.keyDown(trigger, { key: "ArrowDown" }); // keyboard opens it, like Enter or Space
  return screen.getByRole("listbox");
}

describe("the provider picker", () => {
  it("lists every provider type exactly once, grouped by what the servers do", () => {
    const listed = PROVIDER_GROUPS.flatMap((g) => g.providers);
    expect([...listed].sort()).toEqual((Object.keys(PROVIDER_META) as ProviderType[]).sort());
    expect(new Set(listed).size).toBe(listed.length);
    expect(Object.keys(fixture.providers).sort()).toEqual([...listed].sort()); // the server's matrix knows them all
  });

  it("shows labelled sections a screen reader announces as groups", () => {
    const list = openPicker();
    const groups = within(list).getAllByRole("group");
    expect(groups.map((g) => g.getAttribute("aria-labelledby") && document.getElementById(g.getAttribute("aria-labelledby")!)?.textContent)).toEqual(
      PROVIDER_GROUPS.map((g) => g.label),
    );
    const speech = groups[PROVIDER_GROUPS.findIndex((g) => g.label === "Speech")];
    expect(within(speech).getAllByRole("option").map((o) => o.querySelector("[data-testid=capability-icons]")?.previousSibling?.textContent)).toEqual([
      "Piper (text to speech)",
      "whisper.cpp (speech to text)",
      "Voicebox",
    ]);
  });

  it("puts what each provider can serve under its name, from the server's matrix", () => {
    openPicker();
    const claude = screen.getByTestId("provider-option-anthropic");
    expect(within(claude).getByTestId("capability-icons")).toHaveTextContent("💬📝");
    expect(claude).toHaveAccessibleDescription("Can serve: Chat, Completions");
    const piper = screen.getByTestId("provider-option-piper");
    expect(within(piper).getByTestId("capability-icons")).toHaveTextContent("🔊");
    expect(piper).toHaveAccessibleDescription("Can serve: Text to speech");
    // the option's own name stays the provider's name
    expect(screen.getByRole("option", { name: "Anthropic Claude" })).toBe(claude);
  });

  it("fills in the chosen provider's defaults", () => {
    openPicker(); // opened with the keyboard (ArrowDown); moving between options is Radix Select's own
    fireEvent.click(screen.getByRole("option", { name: "Piper (text to speech)" }));
    expect(screen.getByRole("combobox", { name: "Provider" })).toHaveTextContent("Piper (text to speech)");
    expect(screen.getByLabelText("Base URL")).toHaveAttribute("placeholder", "e.g. http://localhost:5000");
    expect(screen.getByTestId("provider-hint")).toHaveTextContent("Voices are discovered from /voices");
    showCapabilities();
    expect(screen.getByLabelText("Text to speech")).toBeChecked();
    expect(screen.getByLabelText("Chat")).toBeDisabled();
  });
});
