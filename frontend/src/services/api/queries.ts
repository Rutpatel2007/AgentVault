import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { api } from "@/services/api/client";
import type {
  ApiKeyRow,
  AuditPage,
  Channel,
  LabRun,
  LabScenario,
  MonitorResponse,
  NotificationRow,
  Operator,
  PredictionAccuracy,
  Reconciliation,
  RequestDetail,
  RunTree,
  SpendResponse,
  TwinComparison,
  UsageResponse,
} from "@/services/api/types";

// Read hooks for the admin API. Every key starts with the resource so a mutation can invalidate it.
// Polling intervals are explicit: the backend has no WebSocket or SSE for the admin API.

export type Bucket = "minute" | "hour" | "day";

export interface SpendFilter {
  since: string;
  until: string;
  bucket: Bucket;
  project_id?: string;
  agent_id?: string;
  provider_mode?: "provider" | "mock";
}

export function useSpend(f: SpendFilter | null, opts: { refetchInterval?: number | false } = {}) {
  return useQuery({
    queryKey: ["spend", f],
    queryFn: ({ signal }) => api.get<SpendResponse>("/admin/spend", { signal, query: { ...f } }),
    enabled: f !== null,
    placeholderData: keepPreviousData,
    refetchInterval: opts.refetchInterval ?? false,
  });
}

export function useUsage(projectId: string | null | undefined, limit = 50, opts: { refetchInterval?: number | false } = {}) {
  return useQuery({
    queryKey: ["usage", projectId, limit],
    queryFn: ({ signal }) => api.get<UsageResponse>(`/admin/projects/${encodeURIComponent(projectId ?? "")}/usage`, { signal, query: { limit } }),
    enabled: !!projectId,
    refetchInterval: opts.refetchInterval ?? 30_000,
  });
}

export interface MonitorFilter {
  project_id?: string;
  agent_id?: string;
  run_id?: string;
  model?: string;
  decision?: string;
  status?: string;
  limit?: number;
}

export function useMonitor(f: MonitorFilter, opts: { refetchInterval?: number | false; enabled?: boolean } = {}) {
  return useQuery({
    queryKey: ["monitor", f],
    queryFn: ({ signal }) => api.get<MonitorResponse>("/admin/monitor", { signal, query: { limit: 50, ...f } }),
    refetchInterval: opts.refetchInterval ?? false,
    enabled: opts.enabled ?? true,
  });
}

export function useRequestDetail(id: string | null) {
  return useQuery({
    queryKey: ["request", id],
    queryFn: ({ signal }) => api.get<RequestDetail>(`/admin/requests/${encodeURIComponent(id ?? "")}`, { signal }),
    enabled: !!id,
  });
}

export function useKeys(projectId: string | null) {
  return useQuery({
    queryKey: ["keys", projectId],
    queryFn: ({ signal }) => api.get<{ keys: ApiKeyRow[] }>(`/admin/projects/${encodeURIComponent(projectId ?? "")}/keys`, { signal }),
    select: (d) => d.keys,
    enabled: !!projectId,
  });
}

export function useReconciliation(projectId: string | null) {
  return useQuery({
    queryKey: ["reconciliation", projectId],
    queryFn: ({ signal }) => api.get<Reconciliation>(`/admin/projects/${encodeURIComponent(projectId ?? "")}/reconciliation`, { signal }),
    enabled: !!projectId,
  });
}

export function useRunTree(projectId: string | null, runId: string | null) {
  return useQuery({
    queryKey: ["run-tree", projectId, runId],
    queryFn: ({ signal }) => api.get<RunTree>(`/admin/projects/${encodeURIComponent(projectId ?? "")}/runs/${encodeURIComponent(runId ?? "")}`, { signal }),
    enabled: !!projectId && !!runId,
  });
}

export function useAccuracy(projectId: string | null) {
  return useQuery({
    queryKey: ["accuracy", projectId],
    queryFn: ({ signal }) => api.get<PredictionAccuracy>(`/admin/projects/${encodeURIComponent(projectId ?? "")}/prediction-accuracy`, { signal }),
    enabled: !!projectId,
  });
}

export function useTwinComparison(projectId: string | null, runId: string | null) {
  return useQuery({
    queryKey: ["twin", projectId, runId],
    queryFn: ({ signal }) => api.get<TwinComparison>(`/admin/projects/${encodeURIComponent(projectId ?? "")}/twin/${encodeURIComponent(runId ?? "")}`, { signal }),
    enabled: !!projectId && !!runId,
  });
}

export interface AuditFilter {
  project_id?: string;
  action?: string;
  actor?: string;
  since?: string;
  until?: string;
  limit?: number;
}

/** Project audit (viewer) or the global log (admin). Paged by before_seq. */
export function useAudit(scope: "global" | string, f: AuditFilter, beforeSeq: number | null) {
  const path = scope === "global" ? "/admin/audit" : `/admin/projects/${encodeURIComponent(scope)}/audit`;
  return useQuery({
    queryKey: ["audit", scope, f, beforeSeq],
    queryFn: ({ signal }) => api.get<AuditPage>(path, { signal, query: { limit: 50, ...f, project_id: scope === "global" ? f.project_id : undefined, before_seq: beforeSeq ?? undefined } }),
    placeholderData: keepPreviousData,
  });
}

export function useLabScenarios() {
  return useQuery({
    queryKey: ["lab", "scenarios"],
    queryFn: ({ signal }) => api.get<{ scenarios: LabScenario[]; live_disabled_reason: string | null }>("/admin/lab/scenarios", { signal }),
    staleTime: 60_000,
  });
}

export function useLabRuns(poll: boolean) {
  return useQuery({
    queryKey: ["lab", "runs"],
    queryFn: ({ signal }) => api.get<{ runs: LabRun[] }>("/admin/lab/runs", { signal, query: { limit: 50 } }),
    select: (d) => d.runs,
    refetchInterval: poll ? 2_000 : false,
  });
}

export function useLabRun(id: string | null, poll: boolean) {
  return useQuery({
    queryKey: ["lab", "run", id],
    queryFn: ({ signal }) => api.get<LabRun>(`/admin/lab/runs/${encodeURIComponent(id ?? "")}`, { signal }),
    enabled: !!id,
    refetchInterval: poll ? 2_000 : false,
  });
}

export function useChannels(enabled: boolean) {
  return useQuery({
    queryKey: ["channels"],
    queryFn: ({ signal }) => api.get<{ channels: Channel[]; events: string[] }>("/admin/notifications/channels", { signal }),
    enabled,
  });
}

export function useDeliveries(enabled: boolean) {
  return useQuery({
    queryKey: ["deliveries"],
    queryFn: ({ signal }) => api.get<{ notifications: NotificationRow[] }>("/admin/notifications", { signal, query: { limit: 100 } }),
    select: (d) => d.notifications,
    enabled,
    refetchInterval: 30_000,
  });
}

export function useOperators(enabled: boolean) {
  return useQuery({
    queryKey: ["operators"],
    queryFn: ({ signal }) => api.get<{ operators: Operator[] }>("/admin/operators", { signal }),
    select: (d) => d.operators,
    enabled,
  });
}
