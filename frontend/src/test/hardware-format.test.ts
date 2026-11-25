import { describe, expect, it } from "vitest";
import { formatBytes, usageTone } from "@/lib/utils";

describe("hardware readouts", () => {
  it("formats memory sizes in binary units with one decimal", () => {
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(1536 * 1024)).toBe("1.5 MB");
    expect(formatBytes(6 * 1024 ** 3)).toBe("6.0 GB");
    expect(formatBytes(2 * 1024 ** 4)).toBe("2.0 TB");
    expect(formatBytes(null)).toBe("—");
    expect(formatBytes(-1)).toBe("—");
  });

  it("tints a meter emerald below 70 %, amber from 70 % and red from 90 %", () => {
    expect(usageTone(12).bar).toBe("bg-emerald-500");
    expect(usageTone(70).bar).toBe("bg-amber-500");
    expect(usageTone(89.9).bar).toBe("bg-amber-500");
    expect(usageTone(90).bar).toBe("bg-red-500");
    expect(usageTone(null)).toEqual({ text: "text-muted-foreground", bar: "bg-muted" });
  });
});
