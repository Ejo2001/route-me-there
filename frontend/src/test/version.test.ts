import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { APP_VERSION, shortSha, versionLabel } from "@/lib/version";

describe("app version", () => {
  it("is frontend/package.json's version, put in by vite.config.ts", () => {
    const pkg = JSON.parse(readFileSync(path.resolve(__dirname, "../../package.json"), "utf8")) as { version: string };
    expect(APP_VERSION).toBe(pkg.version);
    expect(APP_VERSION).toMatch(/^\d+\.\d+\.\d+(-(alpha|beta|rc)\.\d+)?$/);
  });

  it("labels a version with its build's short commit", () => {
    expect(versionLabel("1.1.0")).toBe("v1.1.0");
    expect(versionLabel("1.1.0", null)).toBe("v1.1.0");
    expect(versionLabel("1.1.0", "0123456789abcdef0123456789abcdef01234567")).toBe("v1.1.0 (0123456)");
    expect(versionLabel("1.1.0-rc.1", "dev")).toBe("v1.1.0-rc.1 (dev)");
    expect(shortSha("ABCDEF0123")).toBe("ABCDEF0");
    expect(shortSha("not-a-sha")).toBe("not-a-sha");
  });
});
