import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { TooltipProvider } from "@/components/ui/tooltip";
import { ActionBadge, ProvenanceBadge } from "./badges";
import { KpiCard } from "./kpi";
import { outcomeCounts } from "@/components/charts/charts";
import { utilisation } from "@/utils/budget";
import type { Budget } from "@/services/api/types";

const wrap = (ui: React.ReactNode) => render(<TooltipProvider>{ui}</TooltipProvider>);

const budget = (over: Partial<Budget>): Budget => ({
  id: "b", scope_type: "agent", scope_key: "a", parent_key: null, period: "total", window_start: null, limit_usd: 10, spent_usd: 0,
  reserved_usd: 0, remaining_usd: 10, request_limit: null, request_count: 0, status: "active", child_count: 0, child_limit: null,
  extension_usd: null, extension_expires_at: null, extension_approval_id: null, ...over,
});

describe("utilisation", () => {
  it("uses remaining money (spent + reserved) against the limit plus any approved extension", () => {
    expect(utilisation(budget({ limit_usd: 10, remaining_usd: 2.5 }))).toBeCloseTo(75);
    expect(utilisation(budget({ limit_usd: 10, extension_usd: 10, remaining_usd: 10 }))).toBeCloseTo(50);
    expect(utilisation(budget({ limit_usd: null, remaining_usd: null }))).toBeNull();
    expect(utilisation(budget({ limit_usd: 0, remaining_usd: 0 }))).toBe(100);
  });
});

describe("outcomeCounts", () => {
  it("groups ladder actions into allowed, intervened and refused", () => {
    expect(outcomeCounts({ actions: { ALLOW: 5, WARN: 2, CLAMP: 1, DOWNGRADE: 1, THROTTLE: 3, HOLD: 1, BLOCK: 4 } })).toEqual({ allowed: 5, intervened: 4, refused: 8 });
    expect(outcomeCounts({ actions: {} })).toEqual({ allowed: 0, intervened: 0, refused: 0 });
  });
});

describe("badges", () => {
  it("label ladder actions in words, not only colour", () => {
    wrap(<ActionBadge action="DOWNGRADE" />);
    expect(screen.getByText("Downgrade")).toBeInTheDocument();
  });
  it("mark predictions as simulated", () => {
    wrap(<ProvenanceBadge value="SIMULATED" />);
    expect(screen.getByText("Simulated")).toBeInTheDocument();
  });
});

describe("KpiCard", () => {
  it("shows the change against the previous period", () => {
    wrap(<KpiCard label="Requests" value="150" delta={{ current: 150, previous: 100 }} />);
    expect(screen.getByText(/50\.0%/)).toBeInTheDocument();
  });
  it("does not invent a percentage when the previous period had nothing", () => {
    wrap(<KpiCard label="Requests" value="3" delta={{ current: 3, previous: 0 }} />);
    expect(screen.getByText("no prior data")).toBeInTheDocument();
  });
});
