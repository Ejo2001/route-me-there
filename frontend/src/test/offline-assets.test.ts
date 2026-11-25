import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// Offline-first: the page shell and global styles must never pull fonts, scripts or styles from another host
// (Google Fonts, jsDelivr, unpkg, ...). Everything ships in the Vite bundle.
const REMOTE = /(?:https?:)?\/\/[\w-]+(?:\.[\w-]+)+/g;

describe("offline-first assets", () => {
  it.each(["../../index.html", "../index.css", "../../tailwind.config.js", "../../public/manifest.webmanifest"])("%s references no remote host", (file) => {
    const text = readFileSync(new URL(file, import.meta.url), "utf8");
    expect(text.match(REMOTE) ?? []).toEqual([]);
  });
});
