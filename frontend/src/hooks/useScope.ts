import { useEffect, useMemo, useState } from "react";
import { useQueries } from "@tanstack/react-query";
import { useWorkspace } from "@/app/WorkspaceContext";
import { useProjects } from "@/hooks/useProjects";
import { api } from "@/services/api/client";
import type { ProjectSummary, UsageResponse } from "@/services/api/types";
import type { Bucket } from "@/services/api/queries";

/** Projects the workspace shows: mock-mode projects only when the operator asked for them. */
export function useVisibleProjects() {
  const { projectId, includeMock } = useWorkspace();
  const q = useProjects();
  const all = useMemo(() => q.data ?? [], [q.data]);
  const visible = useMemo(() => all.filter((p) => includeMock || p.provider_mode !== "mock"), [all, includeMock]);
  const selected = projectId === "all" ? visible : all.filter((p) => p.id === projectId);
  return { query: q, all, visible, selected, projectId, includeMock };
}

/**
 * Pages that work on one project (budgets, twin, agents). Uses the workspace project, or the first visible one
 * when the workspace shows "All projects". The operator can still switch in the page.
 */
export function useSingleProject(): { project: ProjectSummary | null; projects: ProjectSummary[]; loading: boolean; error: unknown; setProject: (id: string) => void } {
  const { projectId, setProjectId } = useWorkspace();
  const { query, visible, all } = useVisibleProjects();
  const project = (projectId !== "all" ? all.find((p) => p.id === projectId) : visible[0]) ?? null;
  return { project, projects: projectId !== "all" && project && !visible.includes(project) ? [project, ...visible] : visible, loading: query.isLoading, error: query.error, setProject: setProjectId };
}

/** Usage (project row, budgets, recent requests) of several projects at once. */
export function useUsages(projects: ProjectSummary[], limit = 1) {
  return useQueries({
    queries: projects.slice(0, 50).map((p) => ({
      queryKey: ["usage", p.id, limit],
      queryFn: ({ signal }: { signal: AbortSignal }) => api.get<UsageResponse>(`/admin/projects/${encodeURIComponent(p.id)}/usage`, { signal, query: { limit } }),
      refetchInterval: 30_000,
    })),
  });
}

export type RangeKey = "1h" | "24h" | "7d" | "30d";
export const RANGES: Record<RangeKey, { label: string; ms: number; bucket: Bucket; stepMs: number }> = {
  "1h": { label: "1h", ms: 3_600_000, bucket: "minute", stepMs: 60_000 },
  "24h": { label: "24h", ms: 86_400_000, bucket: "hour", stepMs: 3_600_000 },
  "7d": { label: "7d", ms: 7 * 86_400_000, bucket: "hour", stepMs: 3_600_000 },
  "30d": { label: "30d", ms: 30 * 86_400_000, bucket: "day", stepMs: 86_400_000 },
};

/** A clock that ticks every `ms`, so time windows move without re-rendering on every frame. */
export function useNow(ms: number): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), ms);
    return () => window.clearInterval(id);
  }, [ms]);
  return now;
}

/**
 * The selected window and the previous window of the same length. The end is aligned up to the bucket step so the
 * last bucket is whole and the query key changes only once per minute.
 */
export function useTimeWindows(range: RangeKey) {
  const now = useNow(60_000);
  return useMemo(() => {
    const r = RANGES[range];
    const minute = 60_000;
    const end = Math.ceil(now / minute) * minute;
    const since = end - r.ms;
    return {
      bucket: r.bucket,
      current: { since: new Date(since).toISOString(), until: new Date(end).toISOString() },
      previous: { since: new Date(since - r.ms).toISOString(), until: new Date(since).toISOString() },
    };
  }, [now, range]);
}
