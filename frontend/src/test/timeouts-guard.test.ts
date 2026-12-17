import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

// A raised limit is the last resort for a heavy screen under test (see timeouts.ts): it is always one of the two
// documented limits, and a test that takes the longer one says what is slow about it.
const DIR = __dirname;
const FILES = readdirSync(DIR).filter((f) => /\.test\.tsx?$/.test(f) && f !== "timeouts-guard.test.ts").sort();

describe("raised test limits", () => {
  it("are SLOW_TEST / SLOW_WAIT from timeouts.ts, never a bare number or a file-wide setting", () => {
    const problems: string[] = [];
    for (const file of FILES) {
      readFileSync(path.join(DIR, file), "utf8")
        .split("\n")
        .forEach((line, i) => {
          if (/\{\s*timeout:\s*[\d_]+\s*[,}]/.test(line)) problems.push(`${file}:${i + 1}: a wait's bare timeout: use SLOW_WAIT`);
          if (/^\s*\},\s*[\d_]+\s*\);\s*$/.test(line)) problems.push(`${file}:${i + 1}: a test's bare timeout: use SLOW_TEST`);
          if (/\b(testTimeout|hookTimeout|asyncUtilTimeout)\b|vi\.setConfig/.test(line)) problems.push(`${file}:${i + 1}: a file-wide limit: raise only the slow test or wait`);
        });
    }
    expect(problems).toEqual([]);
  });

  it("every test with SLOW_TEST says above it what is slow", () => {
    const problems: string[] = [];
    let marked = 0;
    for (const file of FILES) {
      const lines = readFileSync(path.join(DIR, file), "utf8").split("\n");
      lines.forEach((line, i) => {
        if (!/^\s*\},\s*SLOW_TEST\);/.test(line)) return;
        marked += 1;
        const indent = line.match(/^\s*/)![0];
        let start = i - 1;
        while (start >= 0 && !lines[start].startsWith(`${indent}it(`)) start -= 1;
        if (start < 1 || !lines[start - 1].trim().startsWith("// slow: ")) problems.push(`${file}:${start + 1}: add a "// slow: <what is heavy>" line above the test`);
      });
    }
    expect(marked).toBeGreaterThan(0);
    expect(problems).toEqual([]);
  });
});
