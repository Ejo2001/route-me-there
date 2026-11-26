import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Avatar, AvatarUpload } from "@/components/Avatar";
import { ApiError, AVATAR_MAX_BYTES, avatarFileProblem, avatarSrc } from "@/lib/api";

const PIC = `/api/avatars/user-${"0123456789abcdef".repeat(2)}.png`;

describe("avatarSrc", () => {
  it("passes only the same-origin paths the server generates", () => {
    expect(avatarSrc(PIC)).toBe(PIC);
    expect(avatarSrc(`/api/avatars/backend-${"f".repeat(32)}.webp`)).not.toBeNull();
    for (const bad of [
      null,
      undefined,
      "",
      "javascript:alert(1)",
      "data:image/png;base64,AAAA",
      "https://gravatar.com/avatar/x.png",
      `//evil.example${PIC}`,
      `/api/avatars/../${"a".repeat(32)}.png`,
      `/api/avatars/user-${"a".repeat(32)}.svg`,
      `${PIC}?x=1`,
      `/api/avatars/user-${"A".repeat(32)}.png`,
    ]) {
      expect(avatarSrc(bad)).toBeNull();
    }
  });
});

describe("avatarFileProblem", () => {
  it("accepts raster images up to 2 MB and explains everything else", () => {
    expect(avatarFileProblem({ type: "image/png", size: 1024 })).toBeNull();
    expect(avatarFileProblem({ type: "image/webp", size: AVATAR_MAX_BYTES })).toBeNull();
    expect(avatarFileProblem({ type: "image/svg+xml", size: 100 })).toMatch(/PNG, JPEG, WebP or GIF/);
    expect(avatarFileProblem({ type: "text/html", size: 100 })).toMatch(/PNG, JPEG, WebP or GIF/);
    expect(avatarFileProblem({ type: "image/jpeg", size: AVATAR_MAX_BYTES + 1 })).toMatch(/at most 2 MB/);
    expect(avatarFileProblem({ type: "image/gif", size: 0 })).toMatch(/empty/);
  });
});

describe("<Avatar />", () => {
  it("shows the picture, and the fallback without one or when it fails to load", () => {
    const { rerender } = render(<Avatar url={PIC} label="alice avatar" fallback={<span>fallback</span>} />);
    const img = screen.getByAltText("alice avatar");
    expect(img.getAttribute("src")).toBe(PIC);
    fireEvent.error(img);
    expect(screen.getByText("fallback")).toBeInTheDocument();
    rerender(<Avatar url="https://cdn.example/x.png" label="alice avatar" fallback={<span>fallback</span>} />);
    expect(screen.queryByRole("img")).toBeNull();
  });

  it("never lets a late error of the replaced picture hide the new one", () => {
    const next = `/api/avatars/user-${"f".repeat(32)}.jpg`;
    const { rerender } = render(<Avatar url={PIC} label="alice avatar" fallback={<span>fallback</span>} />);
    const old = screen.getByAltText("alice avatar");
    rerender(<Avatar url={next} label="alice avatar" fallback={<span>fallback</span>} />);
    // the old file was deleted by the replace: its request fails after the new URL arrived
    fireEvent.error(old);
    expect(screen.getByAltText("alice avatar").getAttribute("src")).toBe(next);
    expect(screen.queryByText("fallback")).toBeNull();
  });
});

describe("<AvatarUpload />", () => {
  const pick = (type: string, size = 10) => {
    const file = new File([new Uint8Array(size)], "pic", { type });
    fireEvent.change(screen.getByLabelText("Upload your avatar"), { target: { files: [file] } });
    return file;
  };

  it("uploads a picked image at once", async () => {
    const onUpload = vi.fn(async () => undefined);
    render(<AvatarUpload id="t" label="your avatar" fallback={<span>none</span>} onUpload={onUpload} onRemove={async () => undefined} />);
    expect(screen.getByRole("button", { name: /Upload image/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Remove/ })).toBeNull();
    const file = pick("image/png");
    await waitFor(() => expect(onUpload).toHaveBeenCalledWith(file));
  });

  it("refuses an SVG or an oversized file before anything is sent", () => {
    const onUpload = vi.fn(async () => undefined);
    render(<AvatarUpload id="t" label="your avatar" fallback={<span>none</span>} onUpload={onUpload} onRemove={async () => undefined} />);
    pick("image/svg+xml");
    expect(screen.getByRole("alert")).toHaveTextContent("PNG, JPEG, WebP or GIF");
    pick("image/png", AVATAR_MAX_BYTES + 1);
    expect(screen.getByRole("alert")).toHaveTextContent("at most 2 MB");
    expect(onUpload).not.toHaveBeenCalled();
  });

  it("offers Remove for an existing picture and shows server errors", async () => {
    const onRemove = vi.fn(async () => {
      throw new ApiError(415, "Not a valid image of that type");
    });
    render(<AvatarUpload id="t" url={PIC} label="your avatar" fallback={<span>none</span>} onUpload={async () => undefined} onRemove={onRemove} />);
    expect(screen.getByRole("button", { name: /Change image/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Remove your avatar" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Not a valid image of that type"));
  });
});
