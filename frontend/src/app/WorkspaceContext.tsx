import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";

// The project the operator is looking at ("all" = every project they can see), kept for the browser tab.
// Mock-mode projects (Security Lab and test projects) are hidden from totals unless the operator asks for them,
// so lab traffic never inflates real spend. The filter is provider_mode, never the project's name.

const KEY = "agentvault.workspace";

interface Workspace {
  projectId: string; // "all" or a project id
  includeMock: boolean;
}

interface WorkspaceState extends Workspace {
  setProjectId: (id: string) => void;
  setIncludeMock: (v: boolean) => void;
}

const Ctx = createContext<WorkspaceState | null>(null);

function load(): Workspace {
  try {
    const raw = window.sessionStorage.getItem(KEY);
    if (raw) {
      const w = JSON.parse(raw) as Partial<Workspace>;
      return { projectId: typeof w.projectId === "string" ? w.projectId : "all", includeMock: w.includeMock === true };
    }
  } catch {
    /* ignore */
  }
  return { projectId: "all", includeMock: false };
}

export function WorkspaceProvider({ children }: { children: ReactNode }) {
  const [ws, setWs] = useState<Workspace>(load);
  const update = useCallback((patch: Partial<Workspace>) => {
    setWs((prev) => {
      const next = { ...prev, ...patch };
      try {
        window.sessionStorage.setItem(KEY, JSON.stringify(next));
      } catch {
        /* ignore */
      }
      return next;
    });
  }, []);
  const value = useMemo<WorkspaceState>(
    () => ({ ...ws, setProjectId: (projectId) => update({ projectId }), setIncludeMock: (includeMock) => update({ includeMock }) }),
    [ws, update],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useWorkspace(): WorkspaceState {
  const v = useContext(Ctx);
  if (!v) throw new Error("useWorkspace must be used inside WorkspaceProvider");
  return v;
}
