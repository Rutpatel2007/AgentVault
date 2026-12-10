import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { Bot } from "lucide-react";
import { PageBody, PageHeader } from "@/components/layout/PageHeader";
import { Card } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Sheet } from "@/components/ui/dialog";
import { Dl, Segmented, Table, Td, Th, UsageBar } from "@/components/ui/controls";
import { ActionBadge, StatusBadge } from "@/components/data/badges";
import { EditLimitButton, KillSwitchButton, scopeLabel } from "@/components/data/budget-actions";
import { SpendChart } from "@/components/charts/charts";
import { EmptyState, ErrorState, LoadingRows } from "@/components/feedback/states";
import { RANGES, useTimeWindows, useUsages, useVisibleProjects, type RangeKey } from "@/hooks/useScope";
import { useMonitor, useSpend } from "@/services/api/queries";
import type { Budget, ProjectDetail } from "@/services/api/types";
import { formatCount, formatTime, formatUsd, microsToUsd } from "@/utils/format";
import { utilisation } from "@/utils/budget";

interface AgentRow {
  name: string;
  project: ProjectDetail;
  total: Budget;
  others: Budget[];
}

export function AgentsPage() {
  const { selected, query } = useVisibleProjects();
  const usages = useUsages(selected);
  const [params, setParams] = useSearchParams();
  const [search, setSearch] = useState(params.get("agent") ?? "");
  const loading = query.isLoading || usages.some((u) => u.isLoading);
  const error = query.error ?? usages.find((u) => u.error)?.error;

  const agents = useMemo<AgentRow[]>(() => {
    const out: AgentRow[] = [];
    for (const u of usages) {
      if (!u.data) continue;
      const rows = u.data.budgets.filter((b) => b.scope_type === "agent");
      for (const total of rows.filter((b) => b.period === "total")) {
        out.push({ name: total.scope_key, project: u.data.project, total, others: rows.filter((b) => b.scope_key === total.scope_key && b.period !== "total") });
      }
    }
    return out.sort((a, b) => b.total.spent_usd - a.total.spent_usd);
  }, [usages]);

  const s = search.trim().toLowerCase();
  const shown = s ? agents.filter((a) => a.name.toLowerCase().includes(s)) : agents;
  const openKey = params.get("agent") && params.get("p") ? `${params.get("p")}/${params.get("agent")}` : null;
  const open = agents.find((a) => `${a.project.id}/${a.name}` === openKey) ?? null;
  const setOpen = (a: AgentRow | null) => {
    const next = new URLSearchParams(params);
    if (a) {
      next.set("agent", a.name);
      next.set("p", a.project.id);
    } else {
      next.delete("agent");
      next.delete("p");
    }
    setParams(next, { replace: true });
  };

  return (
    <>
      <PageHeader title="Agents" description="Agents the gateway has seen (the X-DoW-Agent header), with their budgets and spend." />
      <PageBody>
        <Card>
          <div className="flex flex-wrap items-center gap-2 border-b border-line px-5 py-3">
            <Input aria-label="Search agents" placeholder="Search agents" value={search} onChange={(e) => setSearch(e.target.value)} className="w-64" />
            <span className="text-xs text-subtle">{formatCount(shown.length)} agents</span>
          </div>
          {error ? (
            <ErrorState error={error} />
          ) : loading ? (
            <LoadingRows />
          ) : shown.length === 0 ? (
            <EmptyState title="No agents yet" icon={<Bot />}>
              An agent appears after its first request through the gateway with an X-DoW-Agent header.
            </EmptyState>
          ) : (
            <Table>
              <thead>
                <tr>
                  <Th>Agent</Th>
                  <Th>Project</Th>
                  <Th className="w-[20%]">Budget used</Th>
                  <Th align="right">Spent</Th>
                  <Th align="right">Limit</Th>
                  <Th align="right">Requests</Th>
                  <Th>Status</Th>
                  <Th />
                </tr>
              </thead>
              <tbody>
                {shown.map((a) => {
                  const pct = utilisation(a.total);
                  return (
                    <tr key={`${a.project.id}/${a.name}`} className="hover:bg-card-2/40">
                      <Td>
                        <button type="button" className="font-medium hover:text-accent" onClick={() => setOpen(a)}>
                          {a.name}
                        </button>
                      </Td>
                      <Td className="text-muted">{a.project.name}</Td>
                      <Td>{pct === null ? <span className="text-xs text-subtle">no limit</span> : <div className="flex items-center gap-2"><UsageBar pct={pct} warnAt={a.project.warn_at_pct} killed={a.total.status === "killed"} label={`${a.name} budget used`} /><span className="w-9 text-right text-2xs tabular-nums text-muted">{pct.toFixed(0)}%</span></div>}</Td>
                      <Td align="right">{formatUsd(a.total.spent_usd)}</Td>
                      <Td align="right">{a.total.limit_usd === null ? "—" : formatUsd(a.total.limit_usd)}</Td>
                      <Td align="right">{formatCount(a.total.request_count)}</Td>
                      <Td>
                        <StatusBadge status={a.total.status} />
                      </Td>
                      <Td align="right">
                        <div className="flex justify-end gap-1">
                          <EditLimitButton projectId={a.project.id} budget={a.total} />
                          <KillSwitchButton projectId={a.project.id} budget={a.total} size="icon-sm" />
                        </div>
                      </Td>
                    </tr>
                  );
                })}
              </tbody>
            </Table>
          )}
        </Card>
      </PageBody>
      <AgentSheet agent={open} onClose={() => setOpen(null)} />
    </>
  );
}

function AgentSheet({ agent, onClose }: { agent: AgentRow | null; onClose: () => void }) {
  const [range, setRange] = useState<RangeKey>("24h");
  const w = useTimeWindows(range);
  const spend = useSpend(agent ? { ...w.current, bucket: w.bucket, project_id: agent.project.id, agent_id: agent.name } : null);
  const recent = useMonitor({ project_id: agent?.project.id, agent_id: agent?.name, limit: 15 }, { enabled: !!agent, refetchInterval: 15_000 });
  return (
    <Sheet
      open={!!agent}
      onOpenChange={(v) => !v && onClose()}
      title={agent?.name ?? ""}
      description={agent ? `Agent in ${agent.project.name}` : undefined}
      footer={
        agent ? (
          <>
            <Button asChild variant="ghost" size="sm">
              <Link to={`/monitor?agent=${encodeURIComponent(agent.name)}`}>Open in Live Monitor</Link>
            </Button>
            <KillSwitchButton projectId={agent.project.id} budget={agent.total} />
          </>
        ) : null
      }
    >
      {agent ? (
        <div className="space-y-6">
          <Dl
            items={[
              ["Spent (total)", formatUsd(agent.total.spent_usd)],
              ["Reserved now", formatUsd(agent.total.reserved_usd)],
              ["Limit", agent.total.limit_usd === null ? "none (limited by the project and run budgets)" : formatUsd(agent.total.limit_usd)],
              ["Requests", formatCount(agent.total.request_count)],
              ["Status", <StatusBadge key="s" status={agent.total.status} />],
            ]}
          />
          {agent.others.length ? (
            <div>
              <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-subtle">Periodic budgets</h3>
              <ul className="space-y-1 text-[13px]">
                {agent.others.map((b) => (
                  <li key={b.id} className="flex justify-between gap-3">
                    <span>{scopeLabel(b)}</span>
                    <span className="tabular-nums text-muted">
                      {formatUsd(b.spent_usd)} {b.limit_usd !== null ? `of ${formatUsd(b.limit_usd)}` : ""}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          <div className="flex justify-end">
            <Segmented label="Time range" value={range} onChange={setRange} options={(Object.keys(RANGES) as RangeKey[]).map((k) => ({ value: k, label: RANGES[k].label }))} />
          </div>
          {spend.data ? <SpendChart series={spend.data.series} bucket={spend.data.bucket} height={180} /> : <LoadingRows rows={3} />}
          <div>
            <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-subtle">Recent requests</h3>
            {recent.isError ? (
              <ErrorState error={recent.error} scopedNotFound />
            ) : !recent.data ? (
              <LoadingRows rows={3} />
            ) : recent.data.requests.length === 0 ? (
              <p className="text-[13px] text-muted">None yet.</p>
            ) : (
              <Table>
                <tbody>
                  {recent.data.requests.map((r) => (
                    <tr key={r.request_id}>
                      <Td className="text-muted">{formatTime(r.created_at)}</Td>
                      <Td className="max-w-40 truncate font-mono text-2xs">{r.scope.run_id ?? ""}</Td>
                      <Td>
                        <ActionBadge action={r.action} />
                      </Td>
                      <Td align="right">{r.cost.actual_micros === null ? "—" : formatUsd(microsToUsd(r.cost.actual_micros))}</Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            )}
          </div>
          {agent.project.provider_mode === "mock" ? <Badge>Mock-mode project: no real provider spend</Badge> : null}
        </div>
      ) : null}
    </Sheet>
  );
}
