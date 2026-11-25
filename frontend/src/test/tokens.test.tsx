import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { TokenSplit } from "@/components/TokenSplit";
import { formatTokens } from "@/lib/utils";

describe("token counts", () => {
  it("are always clean non-negative integers", () => {
    expect(formatTokens(220)).toBe("220");
    expect(formatTokens(-5)).toBe("0");
    expect(formatTokens(12.6)).toBe("13");
    expect(formatTokens(null)).toBe("0");
    expect(formatTokens(undefined)).toBe("0");
    expect(formatTokens(Number.NaN)).toBe("0");
  });

  it("never carry a ~ or - prefix, estimated or not", () => {
    render(<TokenSplit prompt={5} completion={220} total={225} estimated />);
    const split = screen.getByTestId("token-split");
    expect(split).toHaveTextContent("Prompt5Completion220Total225");
    expect(split.textContent).not.toMatch(/[~-]/);
    expect(split).toHaveAttribute("title", "5 prompt + 220 completion = 225 total tokens (estimated)");
  });
});
