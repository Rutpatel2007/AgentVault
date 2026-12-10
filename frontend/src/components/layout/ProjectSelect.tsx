import { Select } from "@/components/ui/controls";
import type { ProjectSummary } from "@/services/api/types";

/** In-page project picker for pages that work on one project. Changing it also changes the workspace project. */
export function ProjectSelect({ projects, value, onChange }: { projects: ProjectSummary[]; value: string | undefined; onChange: (id: string) => void }) {
  return (
    <Select aria-label="Project" value={value ?? ""} onChange={(e) => onChange(e.target.value)} className="w-56" disabled={!projects.length}>
      {projects.map((p) => (
        <option key={p.id} value={p.id}>
          {p.name}
          {p.provider_mode === "mock" ? " (mock)" : ""}
        </option>
      ))}
    </Select>
  );
}
