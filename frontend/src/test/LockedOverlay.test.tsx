import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { LockedBadge, LockedOverlay } from "@/components/LockedOverlay";
import { canCreateKeys, canManageBackends, canManageRoutes, isAdmin, type User } from "@/lib/api";

const base: User = { id: 2, username: "bob", role: "user", is_active: true, can_create_keys: false, can_manage_routes: false, can_manage_backends: false, allowed_backends: ["*"], allowed_models: ["*"], rate_limit_rpm: null, rate_limit_rph: null, rate_limit_rpd: null, token_limit_hour: null, token_limit_day: null, token_limit_week: null, token_limit_month: null, created_at: "", updated_at: null, last_login_at: null };

describe("permissions", () => {
  it("derives feature access from role and ACL flags", () => {
    expect(isAdmin(base)).toBe(false);
    expect(canManageRoutes(base)).toBe(false);
    expect(canManageRoutes({ ...base, can_manage_routes: true })).toBe(true);
    expect(canManageBackends({ ...base, role: "admin" })).toBe(true);
    expect(canCreateKeys(base)).toBe(false);
    expect(canCreateKeys(null)).toBe(false);
  });

  it("renders a locked overlay with the standard message and passes children through when unlocked", () => {
    const { rerender } = render(
      <LockedOverlay locked>
        <button type="button">Edit</button>
      </LockedOverlay>,
    );
    expect(screen.getByTestId("locked-overlay")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Contact admin to request access");
    rerender(
      <LockedOverlay locked={false}>
        <button type="button">Edit</button>
      </LockedOverlay>,
    );
    expect(screen.queryByTestId("locked-overlay")).toBeNull();
    expect(screen.getByRole("button", { name: "Edit" })).toBeInTheDocument();
    render(<LockedBadge />);
    expect(screen.getByRole("note")).toHaveTextContent("Contact admin to request access");
  });
});
