import { Check, ChevronsUpDown, FolderKanban } from "lucide-react";
import { useWorkspace } from "@/app/WorkspaceContext";
import { useProjects } from "@/hooks/useProjects";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Badge } from "@/components/ui/badge";

export function ProjectSwitcher() {
  const { projectId, setProjectId, includeMock, setIncludeMock } = useWorkspace();
  const q = useProjects();
  const projects = (q.data ?? []).filter((p) => includeMock || p.provider_mode !== "mock" || p.id === projectId);
  const current = q.data?.find((p) => p.id === projectId);
  const label = projectId === "all" ? "All projects" : (current?.name ?? "Unknown project");

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          className="flex h-8 min-w-0 max-w-[16rem] items-center gap-2 rounded-md border border-line bg-card px-2.5 text-[13px] text-fg hover:border-line-strong"
          aria-label={`Project: ${label}`}
        >
          <FolderKanban className="size-4 shrink-0 text-subtle" aria-hidden />
          <span className="truncate">{label}</span>
          {current?.provider_mode === "mock" ? <Badge tone="neutral">mock</Badge> : null}
          <ChevronsUpDown className="size-3.5 shrink-0 text-subtle" aria-hidden />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="max-h-96 w-72 overflow-y-auto">
        <DropdownMenuLabel>Project</DropdownMenuLabel>
        <DropdownMenuItem onSelect={() => setProjectId("all")}>
          <Check className={projectId === "all" ? "opacity-100" : "opacity-0"} />
          All projects
        </DropdownMenuItem>
        {q.isLoading ? <DropdownMenuLabel>Loading…</DropdownMenuLabel> : null}
        {q.isError ? <DropdownMenuLabel className="text-danger">Could not load projects</DropdownMenuLabel> : null}
        {projects.map((p) => (
          <DropdownMenuItem key={p.id} onSelect={() => setProjectId(p.id)}>
            <Check className={projectId === p.id ? "opacity-100" : "opacity-0"} />
            <span className="min-w-0 flex-1 truncate">{p.name}</span>
            {p.provider_mode === "mock" ? <Badge>mock</Badge> : null}
            {p.status !== "active" ? <Badge tone="warning">{p.status}</Badge> : null}
          </DropdownMenuItem>
        ))}
        <DropdownMenuSeparator />
        <DropdownMenuItem
          onSelect={(e) => {
            e.preventDefault();
            setIncludeMock(!includeMock);
          }}
        >
          <Check className={includeMock ? "opacity-100" : "opacity-0"} />
          Show mock-mode projects
        </DropdownMenuItem>
        <p className="px-2.5 pb-1.5 text-2xs text-subtle">Security Lab and test projects use the free mock provider and are left out of totals.</p>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
