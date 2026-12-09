import { useQuery } from "@tanstack/react-query";
import { api } from "@/services/api/client";
import type { ProjectSummary } from "@/services/api/types";

export function useProjects() {
  return useQuery({
    queryKey: ["projects"],
    queryFn: ({ signal }) => api.get<{ projects: ProjectSummary[] }>("/admin/projects", { signal, query: { limit: 1000 } }),
    select: (d) => d.projects,
    staleTime: 30_000,
  });
}
