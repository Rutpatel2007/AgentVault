import { describe, expect, it } from "vitest";
import { formatRelative, formatUsd, microsToUsd } from "./format";

describe("formatUsd", () => {
  it("never rounds a small real charge to zero", () => {
    expect(formatUsd(0.000107)).toBe("$0.000107");
    expect(formatUsd(12.5)).toBe("$12.50");
    expect(formatUsd(0)).toBe("$0.00");
    expect(formatUsd(null)).toBe("—");
  });
  it("converts micro-USD", () => {
    expect(microsToUsd(107)).toBe(0.000107);
    expect(microsToUsd(null)).toBeNull();
  });
});

describe("formatRelative", () => {
  it("describes recent times", () => {
    const now = new Date("2026-12-09T12:00:00Z");
    expect(formatRelative("2026-12-09T11:59:58Z", now)).toBe("just now");
    expect(formatRelative("2026-12-09T11:58:00Z", now)).toBe("2m ago");
    expect(formatRelative("2026-12-09T09:00:00Z", now)).toBe("3h ago");
    // SQLite rows have no offset: still UTC
    expect(formatRelative("2026-12-09T11:58:00.123456", now)).toBe("2m ago");
    expect(formatRelative("2026-12-09T13:28:00+01:30", now)).toBe("2m ago");
  });
});
