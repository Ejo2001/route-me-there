import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { Logo } from "@/components/Navbar";
import { applyTheme } from "@/lib/theme";

describe("Logo", () => {
  beforeEach(() => {
    applyTheme("dark");
  });

  it("shows the on-dark wordmark on the dark theme and the on-light one on the light theme", async () => {
    render(<Logo />);
    const logo = screen.getByRole("img", { name: "Route Me There" });
    expect(logo.getAttribute("src")).toMatch(/rmt-lockup-wordmark-on-dark\.svg$/);
    applyTheme("light");
    await waitFor(() => expect(logo.getAttribute("src")).toMatch(/rmt-lockup-wordmark-on-light\.svg$/));
    applyTheme("dark");
    await waitFor(() => expect(logo.getAttribute("src")).toMatch(/rmt-lockup-wordmark-on-dark\.svg$/));
  });

  it("starts on the light variant when the page is already light", () => {
    applyTheme("light");
    render(<Logo />);
    expect(screen.getByRole("img", { name: "Route Me There" }).getAttribute("src")).toMatch(/on-light\.svg$/);
  });
});
