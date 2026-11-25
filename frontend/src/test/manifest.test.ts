import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// The web app manifest must meet the browsers' install criteria: name, start URL, a standalone display mode and
// 192 px and 512 px icons that really have those sizes. Every icon ships in public/ (offline-first).

/** A file under frontend/, by a path in a variable: Vite rewrites `new URL()` calls that take a literal. */
function frontendFile(relative: string): Buffer {
  const file = `../../${relative}`;
  return readFileSync(new URL(file, import.meta.url));
}

/** Width and height from a PNG's IHDR chunk. */
function pngSize(png: Buffer): string {
  expect(png.subarray(1, 4).toString("latin1")).toBe("PNG");
  return `${png.readUInt32BE(16)}x${png.readUInt32BE(20)}`;
}

describe("web app manifest", () => {
  const manifest = JSON.parse(frontendFile("public/manifest.webmanifest").toString("utf8"));

  it("is linked from index.html", () => {
    const html = frontendFile("index.html").toString("utf8");
    expect(html).toContain('<link rel="manifest" href="/manifest.webmanifest" />');
  });

  it("meets the install criteria", () => {
    expect(manifest.name).toBe("Route Me There");
    expect(manifest.short_name).toBe("RMT");
    expect(manifest.start_url).toBe("/");
    expect(manifest.display).toBe("standalone");
    expect(manifest.prefer_related_applications).toBeUndefined();
    expect(manifest.icons.map((icon: { sizes: string }) => icon.sizes)).toEqual(expect.arrayContaining(["192x192", "512x512"]));
  });

  it("points at bundled icons of the declared size", () => {
    for (const icon of manifest.icons as { src: string; sizes: string; type: string }[]) {
      expect(icon.src).toMatch(/^\/[\w.-]+\.png$/);
      expect(icon.type).toBe("image/png");
      expect(pngSize(frontendFile(`public${icon.src}`))).toBe(icon.sizes);
    }
  });
});
