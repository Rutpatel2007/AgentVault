import { useMemo, useState, type ReactNode } from "react";
import { Link } from "react-router";
import { Activity, Ban, Bot, CircleDollarSign, Hand, Hourglass, ShieldCheck } from "lucide-react";
import { PageBody, PageHeader } from "@/components/layout/PageHeader";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Segmented, Table, Td, Th, UsageBar } from "@/components/ui/controls";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { KpiCard } from "@/components/data/kpi";
import { ActionBadge, LADDER } from "@/components/data/badges";
import { RequestsChart, SpendChart, outcomeCounts } from "@/components/charts/charts";
import { EmptyState, ErrorState, LoadingRows } from "@/components/feedback/states";
import { useWorkspace } from "@/app/WorkspaceContext";
import { useAuth } from "@/services/auth/AuthContext";
import { RANGES, useTimeWindows, useUsages, useVisibleProjects, type RangeKey } from "@/hooks/useScope";
import { useMonitor, useSpend, type SpendFilter } from "@/services/api/queries";
import { useHeldRuns, usePendingApprovals } from "@/hooks/useAttention";
import { ApiError } from "@/services/api/client";
import { formatCount, formatTime, formatUsd, microsToUsd } from "@/utils/format";
import type { Budget, ProjectSummary } from "@/services/api/types";
import { utilisation } from "@/utils/budget";

export function OverviewPage() {
  const [range, setRange] = useState<RangeKey>("24h");
  const { projectId, includeMock } = useWorkspace();
  const { visible, selected, query: projectsQ } = useVisibleProjects();
  const w = useTimeWindows(range);

  const scope: Pick<SpendFilter, "project_id" | "provider_mode"> = projectId === "all" ? (includeMock ? {} : { provider_mode: "provider" }) : { project_id: projectId };
  const cur = useSpend({ ...w.current, bucket: w.bucket, ...scope }, { refetchInterval: 60_000 });
  const prev = useSpend({ ...w.previous, bucket: RANGES[range].bucket === "minute" ? "hour" : "day", ...scope });

  const t = cur.data?.totals;
  const p = prev.data?.totals;
  const refused = t ? outcomeCounts(t).refused : 0;
  const prevRefused = p ? outcomeCounts(p).refused : 0;

  return (
    <>
      <PageHeader
        title="Overview"
        description="Spend, requests and interventions from the gateway's request log."
        actions={<Segmented label="Time range" value={range} onChange={setRange} options={(Object.keys(RANGES) as RangeKey[]).map((k) => ({ value: k, label: RANGES[k].label }))} />}
      />
      <PageBody>
        {projectsQ.isSuccess && visible.length === 0 && projectId === "all" ? (
          <Card>
            <EmptyState
              title="No projects yet"
              action={
                <Button asChild variant="primary" size="sm">
                  <Link to="/projects">Create a project</Link>
                </Button>
              }
            >
              Create a project and an API key, then point your agents at the gateway. Mock-mode projects (Security Lab) are hidden here unless you include them from the project switcher.
            </EmptyState>
          </Card>
        ) : null}

        {cur.isError ? (
          <Card>
            <ErrorState error={cur.error} onRetry={() => void cur.refetch()} />
          </Card>
        ) : (
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <KpiCard label="Spend (settled)" icon={<CircleDollarSign />} loading={cur.isLoading} value={formatUsd(t?.settled_usd ?? 0)} delta={t && p ? { current: t.settled_usd, previous: p.settled_usd } : null} deltaGoodWhen="neutral" hint={t && t.in_flight > 0 ? <span>{formatCount(t.in_flight)} request(s) still in flight</span> : <span>settled by the ledger</span>} />
            <KpiCard label="Requests" icon={<Activity />} loading={cur.isLoading} value={formatCount(t?.requests ?? 0)} delta={t && p ? { current: t.requests, previous: p.requests } : null} deltaGoodWhen="neutral" hint={t ? <span>{formatCount(t.forwarded)} forwarded</span> : null} />
            <KpiCard label="Refused before provider" icon={<ShieldCheck />} loading={cur.isLoading} value={formatCount(refused)} delta={t && p ? { current: refused, previous: prevRefused } : null} deltaGoodWhen="neutral" hint={t && t.requests ? <span>{((refused / t.requests) * 100).toFixed(1)}% of requests</span> : null} />
            <KpiCard label="Active agents" icon={<Bot />} loading={cur.isLoading} value={formatCount(t?.active_agents ?? 0)} delta={t && p ? { current: t.active_agents, previous: p.active_agents } : null} deltaGoodWhen="neutral" hint={<span>with requests in range</span>} />
          </div>
        )}

        <div className="grid gap-4 xl:grid-cols-2">
          {cur.data ? <SpendChart series={cur.data.series} bucket={cur.data.bucket} /> : <Card><LoadingRows rows={6} /></Card>}
          {cur.data ? <RequestsChart series={cur.data.series} bucket={cur.data.bucket} /> : <Card><LoadingRows rows={6} /></Card>}
        </div>

        <div className="grid gap-4 xl:grid-cols-3">
          <BudgetUtilisation projects={selected} />
          <Interventions actions={t?.actions ?? {}} loading={cur.isLoading} />
        </div>

        <div className="grid gap-4 xl:grid-cols-3">
          <RecentActivity projectId={projectId} includeMock={includeMock} visible={visible} />
          <NeedsAttention selected={selected} />
        </div>
      </PageBody>
    </>
  );
}

function projectBudget(budgets: Budget[]): Budget | undefined {
  return budgets.find((b) => b.scope_type === "project" && b.period === "total");
}

function BudgetUtilisation({ projects }: { projects: ProjectSummary[] }) {
  const usages = useUsages(projects);
  const rows = projects.slice(0, 50).map((p, i) => ({ p, q: usages[i] }));
  return (
    <Card className="xl:col-span-2">
      <CardHeader>
        <div>
          <CardTitle>Budget utilisation</CardTitle>
          <CardDescription>Project total budgets: spent plus reserved against the limit (with any approved extension). Amber from the project's warn threshold.</CardDescription>
        </div>
        <Button asChild size="sm" variant="ghost">
          <Link to="/budgets">Budgets</Link>
        </Button>
      </CardHeader>
      {projects.length === 0 ? (
        <EmptyState title="No projects in view" />
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>Project</Th>
              <Th className="w-[38%]">Used</Th>
              <Th align="right">Spent</Th>
              <Th align="right">Limit</Th>
            </tr>
          </thead>
          <tbody>
            {rows.map(({ p, q }) => {
              const b = q?.data ? projectBudget(q.data.budgets) : undefined;
              const pct = utilisation(b);
              const warn = q?.data?.project.warn_at_pct ?? null;
              return (
                <tr key={p.id}>
                  <Td>
                    <Link to={`/projects?project=${encodeURIComponent(p.id)}`} className="font-medium hover:text-accent">
                      {p.name}
                    </Link>
                    {p.provider_mode === "mock" ? <Badge className="ml-2">mock</Badge> : null}
                  </Td>
                  <Td>
                    {q?.isLoading ? (
                      <span className="text-xs text-subtle">Loading…</span>
                    ) : pct === null ? (
                      <span className="text-xs text-subtle">No limit set</span>
                    ) : (
                      <div className="flex items-center gap-3">
                        <UsageBar pct={pct} warnAt={warn} killed={b?.status === "killed"} label={`${p.name} budget used`} />
                        <span className="w-12 shrink-0 text-right text-xs tabular-nums text-muted">{pct.toFixed(pct < 10 ? 1 : 0)}%</span>
                      </div>
                    )}
                  </Td>
                  <Td align="right">{b ? formatUsd(b.spent_usd) : "—"}</Td>
                  <Td align="right">{b?.limit_usd != null ? formatUsd(b.limit_usd + (b.extension_usd ?? 0)) : "—"}</Td>
                </tr>
              );
            })}
          </tbody>
        </Table>
      )}
    </Card>
  );
}

function Interventions({ actions, loading }: { actions: Record<string, number | undefined>; loading: boolean }) {
  const total = LADDER.reduce((s, l) => s + (actions[l.action] ?? 0), 0);
  return (
    <Card>
      <CardHeader>
        <div>
          <CardTitle>Enforcement actions</CardTitle>
          <CardDescription>What the graduated ladder did in this range.</CardDescription>
        </div>
      </CardHeader>
      {loading ? (
        <LoadingRows rows={4} />
      ) : (
        <ul className="divide-y divide-line/60">
          {LADDER.map((l) => {
            const n = actions[l.action] ?? 0;
            return (
              <li key={l.action} className="flex items-center gap-3 px-5 py-2">
                <span className="w-28">
                  <ActionBadge action={l.action} />
                </span>
                <span className="h-1.5 flex-1 overflow-hidden rounded-full bg-card-2" aria-hidden>
                  <span className="block h-full rounded-full bg-line-strong" style={{ width: total ? `${(n / total) * 100}%` : 0 }} />
                </span>
                <span className="w-12 text-right text-[13px] tabular-nums text-fg">{formatCount(n)}</span>
              </li>
            );
          })}
        </ul>
      )}
    </Card>
  );
}

function RecentActivity({ projectId, includeMock, visible }: { projectId: string; includeMock: boolean; visible: ProjectSummary[] }) {
  const q = useMonitor({ project_id: projectId === "all" ? undefined : projectId, limit: includeMock || projectId !== "all" ? 10 : 50 }, { refetchInterval: 15_000 });
  const names = new Map(visible.map((p) => [p.id, p.name]));
  // With mock projects hidden, drop their rows client-side (the monitor has no provider_mode filter).
  const rows = (q.data?.requests ?? []).filter((r) => projectId !== "all" || includeMock || names.has(r.project_id)).slice(0, 10);
  return (
    <Card className="xl:col-span-2">
      <CardHeader>
        <div>
          <CardTitle>Recent requests</CardTitle>
          <CardDescription>The latest decisions, refreshed every 15 seconds.</CardDescription>
        </div>
        <Button asChild size="sm" variant="ghost">
          <Link to="/monitor">Live Monitor</Link>
        </Button>
      </CardHeader>
      {q.isError ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} scopedNotFound />
      ) : q.isLoading ? (
        <LoadingRows rows={5} />
      ) : rows.length === 0 ? (
        <EmptyState title="No requests yet">Requests appear here as soon as an agent calls the gateway.</EmptyState>
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>Time</Th>
              <Th>Agent / run</Th>
              <Th>Model</Th>
              <Th>Action</Th>
              <Th align="right">Cost</Th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.request_id}>
                <Td className="whitespace-nowrap text-muted">{formatTime(r.created_at)}</Td>
                <Td>
                  <div className="max-w-52 truncate">{r.scope.agent_id ?? <span className="text-subtle">no agent</span>}</div>
                  <div className="max-w-52 truncate font-mono text-2xs text-subtle">{r.scope.run_id ?? ""}</div>
                </Td>
                <Td className="font-mono text-xs">{r.provider.forwarded_model ?? r.provider.requested_model ?? "—"}</Td>
                <Td>
                  <ActionBadge action={r.action} />
                </Td>
                <Td align="right">{r.cost.actual_micros === null ? <span className="text-subtle">—</span> : formatUsd(microsToUsd(r.cost.actual_micros))}</Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
    </Card>
  );
}

function NeedsAttention({ selected }: { selected: ProjectSummary[] }) {
  const { me } = useAuth();
  const scoped = !!me?.project_ids;
  const approvals = usePendingApprovals(!scoped);
  const held = useHeldRuns(!scoped);
  const usages = useUsages(selected);
  const ids = useMemo(() => new Set(selected.map((p) => p.id)), [selected]);
  const nearLimit = usages
    .flatMap((u) => {
      const warn = u.data?.project.warn_at_pct ?? 80;
      return (u.data?.budgets ?? [])
        .filter((b) => b.scope_type === "agent" && b.limit_usd !== null)
        .map((b) => ({ b, pct: utilisation(b) ?? 0, project: u.data!.project }))
        .filter((x) => x.pct >= warn || x.b.status === "killed");
    })
    .sort((a, b) => b.pct - a.pct)
    .slice(0, 5);
  const appr = (approvals.data ?? []).filter((a) => ids.has(a.project_id));
  const heldRuns = (held.data ?? []).filter((h) => ids.has(h.project_id));
  const crossProjectUnavailable = scoped || (approvals.error instanceof ApiError && approvals.error.isNotFound);

  return (
    <Card>
      <CardHeader>
        <div>
          <CardTitle>Needs attention</CardTitle>
          <CardDescription>Waiting for a person, or close to a limit.</CardDescription>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        {crossProjectUnavailable ? (
          <p className="text-[13px] text-muted">Approvals and held runs span projects; operators limited to specific projects cannot list them in this backend version.</p>
        ) : (
          <>
            <AttentionRow icon={<Hand className="text-warning" />} label="Budget approvals pending" count={appr.length} to="/alerts" loading={approvals.isLoading} />
            <AttentionRow icon={<Hourglass className="text-warning" />} label="Runs held by the Digital Twin" count={heldRuns.length} to="/alerts?tab=held" loading={held.isLoading} />
          </>
        )}
        <div>
          <p className="mb-2 flex items-center gap-2 text-[13px] font-medium text-fg">
            <Ban className="size-4 text-subtle" aria-hidden /> Agents near their limit
          </p>
          {nearLimit.length === 0 ? (
            <p className="text-[13px] text-muted">No agent budget is past its warn threshold.</p>
          ) : (
            <ul className="space-y-2.5">
              {nearLimit.map(({ b, pct, project }) => (
                <li key={b.id}>
                  <div className="mb-1 flex items-center justify-between gap-2 text-[13px]">
                    <Link to={`/agents?agent=${encodeURIComponent(b.scope_key)}`} className="truncate hover:text-accent">
                      {b.scope_key}
                    </Link>
                    <span className="shrink-0 text-xs text-muted">{b.status === "killed" ? "killed" : `${pct.toFixed(0)}%`} · {project.name}</span>
                  </div>
                  <UsageBar pct={pct} warnAt={project.warn_at_pct} killed={b.status === "killed"} label={`${b.scope_key} budget used`} />
                </li>
              ))}
            </ul>
          )}
        </div>
      </CardContent>
    </Card>
  );
}

function AttentionRow({ icon, label, count, to, loading }: { icon: ReactNode; label: string; count: number; to: string; loading: boolean }) {
  return (
    <Link to={to} className="flex items-center justify-between gap-3 rounded-md border border-line bg-card-2/50 px-3 py-2.5 hover:border-line-strong">
      <span className="flex items-center gap-2 text-[13px] text-fg [&_svg]:size-4">
        {icon}
        {label}
      </span>
      <span className="text-sm font-semibold tabular-nums text-fg">{loading ? "…" : count}</span>
    </Link>
  );
}
