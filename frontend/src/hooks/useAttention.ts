import { useQuery } from "@tanstack/react-query";
import { api } from "@/services/api/client";
import type { ApprovalSummary, HeldRunSummary } from "@/services/api/types";

// Items waiting for a person: pending budget approvals and runs the Digital Twin held. Both endpoints span projects,
// so the backend answers 404 to a project-scoped operator; callers show that as "not available", not as "none".
export function usePendingApprovals(enabled = true) {
  return useQuery({
    queryKey: ["approvals", "pending"],
    queryFn: ({ signal }) =>
      api.get<{ approvals: ApprovalSummary[] }>("/admin/approvals", { signal, query: { status: "pending", limit: 50 } }),
    select: (d) => d.approvals,
    refetchInterval: 30_000,
    enabled,
  });
}

export function useHeldRuns(enabled = true) {
  return useQuery({
    queryKey: ["held-runs"],
    queryFn: ({ signal }) => api.get<{ held_runs: HeldRunSummary[] }>("/admin/held-runs", { signal, query: { limit: 50 } }),
    select: (d) => d.held_runs,
    refetchInterval: 30_000,
    enabled,
  });
}
