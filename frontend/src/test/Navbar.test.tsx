import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { Navbar } from "@/components/Navbar";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { User } from "@/lib/api";
import { APP_VERSION } from "@/lib/version";

const auth = vi.hoisted(() => ({ user: null as Partial<User> | null }));
vi.mock("@/auth", () => ({ useAuth: () => ({ user: auth.user, logout: async () => undefined }) }));

const renderNavbar = () =>
  render(
    <MemoryRouter>
      <TooltipProvider>
        <Navbar connected />
      </TooltipProvider>
    </MemoryRouter>,
  );

describe("Navbar avatar", () => {
  it("shows the signed-in account's avatar next to its name", () => {
    const pic = `/api/avatars/user-${"d".repeat(32)}.jpg`;
    auth.user = { id: 2, username: "bob", role: "user", avatar_url: pic };
    renderNavbar();
    expect(screen.getByAltText("bob avatar").getAttribute("src")).toBe(pic);
    expect(screen.queryByTestId("navbar-avatar-fallback")).toBeNull();
  });

  it("falls back to a person icon without one", () => {
    auth.user = { id: 2, username: "bob", role: "user", avatar_url: null };
    renderNavbar();
    expect(screen.queryByAltText("bob avatar")).toBeNull();
    expect(screen.getByTestId("navbar-avatar-fallback")).toBeInTheDocument();
  });
});

describe("Navbar version", () => {
  it("shows the web UI's version next to the logo", () => {
    auth.user = { id: 1, username: "admin", role: "admin", avatar_url: null };
    renderNavbar();
    expect(screen.getByTestId("app-version")).toHaveTextContent(`v${APP_VERSION}`);
  });
});
