import { useState } from "react";
import { Link, useSearchParams } from "react-router";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { PageBody, PageHeader } from "@/components/layout/PageHeader";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Modal } from "@/components/ui/dialog";
import { FieldHint, Input, Label } from "@/components/ui/input";
import { Select, Table, Td, Th, UsageBar } from "@/components/ui/controls";
import { StatusBadge } from "@/components/data/badges";
import { EmptyState, ErrorState, InlineError, LoadingRows } from "@/components/feedback/states";
import { useUsages, useVisibleProjects } from "@/hooks/useScope";
import { useWorkspace } from "@/app/WorkspaceContext";
import { useAuth } from "@/services/auth/AuthContext";
import { can } from "@/services/auth/roles";
import { api } from "@/services/api/client";
import type { ProjectDetail } from "@/services/api/types";
import { formatCount, formatDateTime, formatUsd } from "@/utils/format";
import { utilisation } from "@/utils/budget";
import { ProjectDetailView } from "./ProjectDetail";

export function ProjectsPage() {
  const [params] = useSearchParams();
  const id = params.get("project");
  return id ? <ProjectDetailView projectId={id} /> : <ProjectList />;
}

function ProjectList() {
  const { me } = useAuth();
  const { visible, query, includeMock } = useVisibleProjects();
  const { setIncludeMock } = useWorkspace();
  const usages = useUsages(visible);
  const [creating, setCreating] = useState(false);
  return (
    <>
      <PageHeader
        title="Projects"
        description="Each project has its own budgets, policies and API keys."
        actions={
          can(me?.role, "admin") ? (
            <Button variant="primary" onClick={() => setCreating(true)}>
              <Plus /> New project
            </Button>
          ) : null
        }
      />
      <PageBody>
        <Card>
          {query.isError ? (
            <ErrorState error={query.error} onRetry={() => void query.refetch()} />
          ) : query.isLoading ? (
            <LoadingRows />
          ) : visible.length === 0 ? (
            <EmptyState title="No projects" action={can(me?.role, "admin") ? <Button size="sm" variant="primary" onClick={() => setCreating(true)}><Plus /> New project</Button> : null}>
              {includeMock ? "Create the first project to get an API key for your agents." : "Mock-mode projects are hidden. Create a project, or show mock projects."}
            </EmptyState>
          ) : (
            <Table>
              <thead>
                <tr>
                  <Th>Name</Th>
                  <Th>Status</Th>
                  <Th>Provider</Th>
                  <Th className="w-[22%]">Budget used</Th>
                  <Th align="right">Spent</Th>
                  <Th align="right">Requests</Th>
                  <Th>Created</Th>
                </tr>
              </thead>
              <tbody>
                {visible.map((p, i) => {
                  const u = usages[i]?.data;
                  const b = u?.budgets.find((x) => x.scope_type === "project" && x.period === "total");
                  const pct = utilisation(b);
                  return (
                    <tr key={p.id} className="hover:bg-card-2/40">
                      <Td>
                        <Link to={`/projects?project=${encodeURIComponent(p.id)}`} className="font-medium hover:text-accent">
                          {p.name}
                        </Link>
                        <div className="font-mono text-2xs text-subtle">{p.id}</div>
                      </Td>
                      <Td>
                        <StatusBadge status={p.status} />
                      </Td>
                      <Td>{p.provider_mode === "mock" ? <Badge>mock</Badge> : <Badge tone="accent">provider</Badge>}</Td>
                      <Td>
                        {pct === null ? (
                          <span className="text-xs text-subtle">{u ? "No limit" : "…"}</span>
                        ) : (
                          <div className="flex items-center gap-2">
                            <UsageBar pct={pct} warnAt={u?.project.warn_at_pct} killed={b?.status === "killed"} label={`${p.name} budget used`} />
                            <span className="w-10 text-right text-xs tabular-nums text-muted">{pct.toFixed(0)}%</span>
                          </div>
                        )}
                      </Td>
                      <Td align="right">{b ? formatUsd(b.spent_usd) : "—"}</Td>
                      <Td align="right">{b ? formatCount(b.request_count) : "—"}</Td>
                      <Td className="whitespace-nowrap text-muted">{formatDateTime(p.created_at)}</Td>
                    </tr>
                  );
                })}
              </tbody>
            </Table>
          )}
        </Card>
        {!includeMock ? (
          <p className="text-xs text-subtle">
            Mock-mode projects (Security Lab runs, tests) are hidden.{" "}
            <button type="button" className="text-accent hover:underline" onClick={() => setIncludeMock(true)}>
              Show them
            </button>
          </p>
        ) : null}
      </PageBody>
      {creating ? <CreateProjectDialog onClose={() => setCreating(false)} /> : null}
    </>
  );
}

function CreateProjectDialog({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const { setProjectId } = useWorkspace();
  const [name, setName] = useState("");
  const [mode, setMode] = useState<"provider" | "mock">("provider");
  const [budget, setBudget] = useState("");
  const [warn, setWarn] = useState("80");
  const [err, setErr] = useState<string | null>(null);
  const m = useMutation({
    mutationFn: (body: Record<string, unknown>) => api.post<ProjectDetail>("/admin/projects", body),
    onSuccess: (p) => {
      void qc.invalidateQueries({ queryKey: ["projects"] });
      setProjectId(p.id);
      onClose();
    },
  });
  const submit = () => {
    setErr(null);
    if (!name.trim()) return setErr("Give the project a name.");
    const body: Record<string, unknown> = { name: name.trim(), provider_mode: mode };
    if (budget.trim()) {
      const v = Number(budget);
      if (!Number.isFinite(v) || v < 0) return setErr("The budget must be an amount in USD.");
      body.budget_usd = v;
    }
    if (warn.trim()) {
      const w = Number(warn);
      if (!Number.isInteger(w) || w < 1 || w > 100) return setErr("The warn threshold is a whole percentage from 1 to 100.");
      body.warn_at_pct = w;
    }
    m.mutate(body);
  };
  return (
    <Modal
      open
      onOpenChange={(v) => !v && onClose()}
      title="New project"
      description="A project groups agents under one budget and one set of policies."
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" onClick={submit} loading={m.isPending}>
            Create project
          </Button>
        </>
      }
    >
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <div>
          <Label htmlFor="np-name">Name</Label>
          <Input id="np-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={200} autoFocus />
        </div>
        <div>
          <Label htmlFor="np-mode">Provider</Label>
          <Select id="np-mode" value={mode} onChange={(e) => setMode(e.target.value as "provider" | "mock")} className="w-full">
            <option value="provider">Configured provider (real calls, real money)</option>
            <option value="mock">Built-in mock provider (free, for testing)</option>
          </Select>
          <FieldHint>Fixed at creation. Mock projects never reach the configured provider.</FieldHint>
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <Label htmlFor="np-budget">Total budget (USD)</Label>
            <Input id="np-budget" inputMode="decimal" value={budget} onChange={(e) => setBudget(e.target.value)} placeholder="No limit" />
          </div>
          <div>
            <Label htmlFor="np-warn">Warn at (%)</Label>
            <Input id="np-warn" inputMode="numeric" value={warn} onChange={(e) => setWarn(e.target.value)} />
          </div>
        </div>
        <FieldHint>Agent, run and key budgets and the rest of the policy can be set after creation.</FieldHint>
        {err ? <InlineError>{err}</InlineError> : null}
        {m.error ? <InlineError>{m.error.message}</InlineError> : null}
        <button type="submit" className="hidden" />
      </form>
    </Modal>
  );
}
