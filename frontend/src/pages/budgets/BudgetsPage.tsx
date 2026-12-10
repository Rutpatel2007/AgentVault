import { useMemo, useState } from "react";
import { CircleCheck, CircleX, GitBranch, Plus } from "lucide-react";
import { PageBody, PageHeader } from "@/components/layout/PageHeader";
import { ProjectSelect } from "@/components/layout/ProjectSelect";
import { Card, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Sheet } from "@/components/ui/dialog";
import { Select, Table, Tabs, TabsContent, TabsList, TabsTrigger, Td, Th, UsageBar } from "@/components/ui/controls";
import { Input, Label } from "@/components/ui/input";
import { ActionBadge, LADDER, StatusBadge } from "@/components/data/badges";
import { EditLimitButton, EditLimitDialog, KillSwitchButton } from "@/components/data/budget-actions";
import { EmptyState, ErrorState, LoadingRows } from "@/components/feedback/states";
import { useSingleProject } from "@/hooks/useScope";
import { useUsage } from "@/services/api/queries";
import { useAuth } from "@/services/auth/AuthContext";
import { can } from "@/services/auth/roles";
import type { Budget, ProjectDetail } from "@/services/api/types";
import { formatCount, formatUsd, parseApiDate } from "@/utils/format";
import { utilisation } from "@/utils/budget";
import { PolicyForm } from "./PolicyForm";
import { RunTreeSheet } from "./RunTreeSheet";

const SCOPE_ORDER = { project: 0, key: 1, agent: 2, run: 3 } as const;
const PERIOD_ORDER = { total: 0, month: 1, day: 2, minute: 3 } as const;

export function BudgetsPage() {
  const { project, projects, loading, error, setProject } = useSingleProject();
  const usage = useUsage(project?.id, 1, { refetchInterval: 15_000 });
  return (
    <>
      <PageHeader title="Budgets & Policies" description="Every budget the gateway enforces for a project, and the graduated ladder it applies." actions={<ProjectSelect projects={projects} value={project?.id} onChange={setProject} />} />
      <PageBody>
        {error ? (
          <ErrorState error={error} />
        ) : loading || (project && usage.isLoading) ? (
          <LoadingRows />
        ) : !project ? (
          <Card>
            <EmptyState title="No project selected">Create a project first.</EmptyState>
          </Card>
        ) : usage.isError ? (
          <Card>
            <ErrorState error={usage.error} onRetry={() => void usage.refetch()} />
          </Card>
        ) : usage.data ? (
          <Tabs defaultValue="budgets">
            <TabsList>
              <TabsTrigger value="budgets">Budget hierarchy</TabsTrigger>
              <TabsTrigger value="ladder">Enforcement ladder</TabsTrigger>
            </TabsList>
            <TabsContent value="budgets" className="mt-5">
              <Hierarchy project={usage.data.project} budgets={usage.data.budgets} />
            </TabsContent>
            <TabsContent value="ladder" className="mt-5 space-y-5">
              <LadderSummary project={usage.data.project} />
              <PolicyForm project={usage.data.project} />
            </TabsContent>
          </Tabs>
        ) : null}
      </PageBody>
    </>
  );
}

function LadderSummary({ project: p }: { project: ProjectDetail }) {
  const state: Record<string, { on: boolean; text: string }> = {
    ALLOW: { on: true, text: "Within every budget" },
    WARN: { on: p.warn_at_pct !== null, text: p.warn_at_pct !== null ? `At ${p.warn_at_pct}% of a budget` : "No threshold set" },
    THROTTLE: { on: p.key_requests_per_minute !== null, text: p.key_requests_per_minute !== null ? `${p.key_requests_per_minute} req/min per key` : "No rate limit" },
    CLAMP: { on: p.allow_clamp, text: p.allow_clamp ? `Down to ${p.min_output_tokens} output tokens` : "Off" },
    DOWNGRADE: { on: !!p.downgrade_models && Object.keys(p.downgrade_models).length > 0, text: p.downgrade_models ? `${Object.keys(p.downgrade_models).length} model mapping(s)` : "No model map" },
    HOLD: { on: true, text: p.approval_ttl_s ? `Approvals expire after ${Math.round(p.approval_ttl_s / 3600)} h` : "Approvals do not expire" },
    BLOCK: { on: true, text: "Always on" },
  };
  return (
    <Card>
      <CardHeader>
        <div>
          <CardTitle>How {p.name} responds as money runs out</CardTitle>
          <CardDescription>Each request is checked against every budget it belongs to; the least permissive stage wins.</CardDescription>
        </div>
      </CardHeader>
      <ol className="grid gap-px bg-line sm:grid-cols-2 xl:grid-cols-7">
        {LADDER.map((l, i) => (
          <li key={l.action} className="bg-card p-4">
            <div className="mb-2 flex items-center justify-between">
              <span className="font-mono text-2xs text-subtle">{i + 1}</span>
              {state[l.action]!.on ? <CircleCheck className="size-4 text-success" aria-label="configured" /> : <CircleX className="size-4 text-subtle" aria-label="not configured" />}
            </div>
            <ActionBadge action={l.action} />
            <p className="mt-2 text-xs text-muted">{state[l.action]!.text}</p>
          </li>
        ))}
      </ol>
    </Card>
  );
}

function sortBudgets(rows: Budget[]): Budget[] {
  return [...rows].sort((a, b) => SCOPE_ORDER[a.scope_type] - SCOPE_ORDER[b.scope_type] || PERIOD_ORDER[a.period] - PERIOD_ORDER[b.period] || a.scope_key.localeCompare(b.scope_key));
}

function Hierarchy({ project, budgets }: { project: ProjectDetail; budgets: Budget[] }) {
  const { me } = useAuth();
  const [scope, setScope] = useState<"all" | Budget["scope_type"]>("all");
  const [search, setSearch] = useState("");
  const [run, setRun] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const rows = useMemo(() => {
    const s = search.trim().toLowerCase();
    return sortBudgets(budgets).filter((b) => (scope === "all" || b.scope_type === scope) && (!s || b.scope_key.toLowerCase().includes(s)));
  }, [budgets, scope, search]);
  const counts = budgets.reduce<Record<string, number>>((m, b) => ({ ...m, [b.scope_type]: (m[b.scope_type] ?? 0) + 1 }), {});
  return (
    <Card>
      <CardHeader>
        <div>
          <CardTitle>Budget hierarchy</CardTitle>
          <CardDescription>Project → key → agent → run (child runs show their parent). Spent and reserved come from the ledger counters; utilisation includes approved extensions.</CardDescription>
        </div>
        {can(me?.role, "admin") ? (
          <Button size="sm" onClick={() => setAdding(true)}>
            <Plus /> Set a budget
          </Button>
        ) : null}
      </CardHeader>
      <div className="flex flex-wrap items-center gap-2 border-b border-line px-5 py-3">
        <Select aria-label="Scope" value={scope} onChange={(e) => setScope(e.target.value as typeof scope)} className="w-44">
          <option value="all">All scopes ({budgets.length})</option>
          {(["project", "key", "agent", "run"] as const).map((s) => (
            <option key={s} value={s}>
              {s[0]!.toUpperCase() + s.slice(1)} ({counts[s] ?? 0})
            </option>
          ))}
        </Select>
        <Input aria-label="Search scopes" placeholder="Search key, agent or run" value={search} onChange={(e) => setSearch(e.target.value)} className="w-64" />
      </div>
      {rows.length === 0 ? (
        <EmptyState title="No budgets match">Agent, run and key budgets appear the first time the gateway sees them.</EmptyState>
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>Scope</Th>
              <Th>Period</Th>
              <Th className="w-[18%]">Used</Th>
              <Th align="right">Spent</Th>
              <Th align="right">Reserved</Th>
              <Th align="right">Limit</Th>
              <Th align="right">Requests</Th>
              <Th>Status</Th>
              <Th />
            </tr>
          </thead>
          <tbody>
            {rows.map((b) => {
              const pct = utilisation(b);
              return (
                <tr key={b.id}>
                  <Td>
                    <div className="flex items-center gap-2">
                      <Badge>{b.scope_type}</Badge>
                      {b.scope_type === "run" ? (
                        <button type="button" className="max-w-56 truncate font-mono text-xs hover:text-accent" onClick={() => setRun(b.scope_key)} title="Show run tree">
                          {b.scope_key}
                        </button>
                      ) : (
                        <span className="max-w-56 truncate font-mono text-xs">{b.scope_key || project.name}</span>
                      )}
                    </div>
                    {b.parent_key ? <div className="mt-0.5 pl-1 text-2xs text-subtle">↳ child of {b.parent_key}</div> : null}
                  </Td>
                  <Td className="text-muted">{b.period}{b.window_start ? <div className="whitespace-nowrap text-2xs text-subtle">from {parseApiDate(b.window_start).toLocaleDateString(undefined, { month: "short", day: "numeric" })}</div> : null}</Td>
                  <Td>{pct === null ? <span className="text-xs text-subtle">no limit</span> : <div className="flex items-center gap-2"><UsageBar pct={pct} warnAt={project.warn_at_pct} killed={b.status === "killed"} label={`${b.scope_type} ${b.scope_key} used`} /><span className="w-9 text-right text-2xs tabular-nums text-muted">{pct.toFixed(0)}%</span></div>}</Td>
                  <Td align="right">{formatUsd(b.spent_usd)}</Td>
                  <Td align="right" className="text-muted">{formatUsd(b.reserved_usd)}</Td>
                  <Td align="right">
                    {b.limit_usd === null ? "—" : formatUsd(b.limit_usd)}
                    {b.extension_usd ? <div className="text-2xs text-warning">+{formatUsd(b.extension_usd)} approved</div> : null}
                  </Td>
                  <Td align="right">
                    {formatCount(b.request_count)}
                    {b.request_limit ? <span className="text-subtle"> / {formatCount(b.request_limit)}</span> : null}
                  </Td>
                  <Td>
                    <StatusBadge status={b.status} />
                  </Td>
                  <Td align="right">
                    <div className="flex justify-end gap-1">
                      {b.scope_type === "run" ? (
                        <Button size="icon-sm" variant="ghost" onClick={() => setRun(b.scope_key)} aria-label={`Run tree of ${b.scope_key}`}>
                          <GitBranch />
                        </Button>
                      ) : null}
                      <EditLimitButton projectId={project.id} budget={b} />
                      <KillSwitchButton projectId={project.id} budget={b} size="icon-sm" />
                    </div>
                  </Td>
                </tr>
              );
            })}
          </tbody>
        </Table>
      )}
      <RunTreeSheet projectId={project.id} runId={run} onClose={() => setRun(null)} />
      {adding ? <NewBudget projectId={project.id} onClose={() => setAdding(false)} /> : null}
    </Card>
  );
}

function NewBudget({ projectId, onClose }: { projectId: string; onClose: () => void }) {
  const [scopeType, setScopeType] = useState<Budget["scope_type"]>("agent");
  const [key, setKey] = useState("");
  const [period, setPeriod] = useState<Budget["period"]>("total");
  const [ready, setReady] = useState(false);
  if (ready) return <EditLimitDialog isNew projectId={projectId} budget={{ scope_type: scopeType, scope_key: scopeType === "project" ? "" : key.trim(), period, limit_usd: null, request_limit: null, spent_usd: 0 }} onClose={onClose} />;
  return (
    <Sheet
      open
      onOpenChange={(v) => !v && onClose()}
      title="Set a budget"
      description="Budgets for agents, runs and keys are created on first use; set one ahead of time here."
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" disabled={scopeType !== "project" && !key.trim()} onClick={() => setReady(true)}>
            Next
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <div>
          <Label htmlFor="nb-scope">Scope</Label>
          <Select id="nb-scope" value={scopeType} onChange={(e) => setScopeType(e.target.value as Budget["scope_type"])} className="w-full">
            <option value="project">Project</option>
            <option value="key">API key</option>
            <option value="agent">Agent</option>
            <option value="run">Run</option>
          </Select>
        </div>
        {scopeType !== "project" ? (
          <div>
            <Label htmlFor="nb-key">{scopeType === "key" ? "Key id (key_…)" : scopeType === "agent" ? "Agent name" : "Run id"}</Label>
            <Input id="nb-key" value={key} onChange={(e) => setKey(e.target.value)} />
          </div>
        ) : null}
        <div>
          <Label htmlFor="nb-period">Period</Label>
          <Select id="nb-period" value={period} onChange={(e) => setPeriod(e.target.value as Budget["period"])} className="w-full">
            <option value="total">Total</option>
            <option value="month">Per month</option>
            <option value="day">Per day</option>
            <option value="minute">Per minute</option>
          </Select>
        </div>
      </div>
    </Sheet>
  );
}

