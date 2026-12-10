import { useMemo, useState } from "react";
import { useSearchParams } from "react-router";
import { Pause, Play, RefreshCw, X } from "lucide-react";
import { PageBody, PageHeader } from "@/components/layout/PageHeader";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, Table, Td, Th } from "@/components/ui/controls";
import { StatusDot } from "@/components/ui/badge";
import { ActionBadge, LADDER, StatusBadge } from "@/components/data/badges";
import { EmptyState, ErrorState, LoadingRows } from "@/components/feedback/states";
import { useWorkspace } from "@/app/WorkspaceContext";
import { useVisibleProjects } from "@/hooks/useScope";
import { useNow } from "@/hooks/useScope";
import type { MonitorFilter } from "@/services/api/queries";
import { formatCount, formatRelative, formatTime, formatUsd, microsToUsd } from "@/utils/format";
import { cn } from "@/utils/cn";
import { useMonitorFeed } from "./useMonitorFeed";
import { RequestDrawer } from "./RequestDrawer";

const INTERVALS = [
  { value: "2000", label: "Every 2 s" },
  { value: "5000", label: "Every 5 s" },
  { value: "15000", label: "Every 15 s" },
  { value: "60000", label: "Every minute" },
];

export function MonitorPage() {
  const { projectId } = useWorkspace();
  const [params, setParams] = useSearchParams();
  const filter: MonitorFilter = {
    project_id: projectId === "all" ? undefined : projectId,
    agent_id: params.get("agent") ?? undefined,
    run_id: params.get("run") ?? undefined,
    model: params.get("model") ?? undefined,
    decision: params.get("decision") ?? undefined,
    status: params.get("status") ?? undefined,
  };
  const key = JSON.stringify(filter);
  const set = (k: string, v: string) => {
    const next = new URLSearchParams(params);
    if (v) next.set(k, v);
    else next.delete(k);
    setParams(next, { replace: true });
  };
  const active = ["agent", "run", "model", "decision", "status", "action"].some((k) => params.get(k));

  return (
    <>
      <PageHeader title="Live Monitor" description="Every gateway request as it is reserved, forwarded and settled. Updated by polling the request log." />
      <PageBody>
        <Card className="p-3">
          <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => e.preventDefault()} aria-label="Filters">
            <FilterInput label="Agent" value={params.get("agent") ?? ""} onCommit={(v) => set("agent", v)} />
            <FilterInput label="Run" value={params.get("run") ?? ""} onCommit={(v) => set("run", v)} />
            <FilterInput label="Model" value={params.get("model") ?? ""} onCommit={(v) => set("model", v)} />
            <label className="text-xs text-muted">
              <span className="mb-1 block">Decision</span>
              <Select value={params.get("decision") ?? ""} onChange={(e) => set("decision", e.target.value)} className="w-32">
                <option value="">Any</option>
                <option value="ALLOW">Allowed</option>
                <option value="HOLD">Held</option>
                <option value="BLOCK">Blocked</option>
              </Select>
            </label>
            <label className="text-xs text-muted">
              <span className="mb-1 block">Action</span>
              <Select value={params.get("action") ?? ""} onChange={(e) => set("action", e.target.value)} className="w-32">
                <option value="">Any</option>
                {LADDER.map((l) => (
                  <option key={l.action} value={l.action}>
                    {l.label}
                  </option>
                ))}
              </Select>
            </label>
            <label className="text-xs text-muted">
              <span className="mb-1 block">Status</span>
              <Select value={params.get("status") ?? ""} onChange={(e) => set("status", e.target.value)} className="w-32">
                <option value="">Any</option>
                <option value="in_flight">In flight</option>
                <option value="completed">Completed</option>
                <option value="blocked">Blocked</option>
                <option value="failed">Failed</option>
              </Select>
            </label>
            {active ? (
              <Button type="button" variant="ghost" size="sm" onClick={() => setParams(new URLSearchParams(), { replace: true })}>
                <X /> Clear
              </Button>
            ) : null}
          </form>
        </Card>
        <Feed key={key} filter={filter} action={params.get("action")} />
      </PageBody>
    </>
  );
}

function FilterInput({ label, value, onCommit }: { label: string; value: string; onCommit: (v: string) => void }) {
  const [v, setV] = useState(value);
  return (
    <label className="text-xs text-muted">
      <span className="mb-1 block">{label}</span>
      <Input
        value={v}
        onChange={(e) => setV(e.target.value)}
        onBlur={() => v.trim() !== value && onCommit(v.trim())}
        onKeyDown={(e) => {
          if (e.key === "Enter") onCommit(v.trim());
        }}
        placeholder="Any"
        className="h-9 w-36"
      />
    </label>
  );
}

function Feed({ filter, action }: { filter: MonitorFilter; action: string | null }) {
  const [interval, setIntervalMs] = useState("5000");
  const [paused, setPaused] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const feed = useMonitorFeed(filter, paused ? null : Number(interval));
  const now = useNow(1000);
  const { all } = useVisibleProjects();
  const names = useMemo(() => new Map(all.map((p) => [p.id, p.name])), [all]);
  const rows = action ? feed.rows.filter((r) => r.action === action) : feed.rows;
  const stale = feed.lastUpdated && !paused && now - feed.lastUpdated.getTime() > Number(interval) * 3 + 5000;

  return (
    <Card>
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-4 py-3">
        <div className="flex items-center gap-2 text-[13px]" aria-live="polite">
          <StatusDot tone={feed.error ? "danger" : paused ? "neutral" : stale ? "warning" : "success"} pulse={!paused && !feed.error && !stale} />
          <span className="text-fg">{feed.error ? "Update failed" : paused ? "Paused" : stale ? "Updates delayed" : "Polling"}</span>
          <span className="text-muted">· updated {feed.lastUpdated ? formatRelative(feed.lastUpdated, new Date(now)) : "never"}</span>
          <span className="text-subtle">· {formatCount(rows.length)} shown</span>
        </div>
        <div className="flex items-center gap-2">
          <Select aria-label="Polling interval" value={interval} onChange={(e) => setIntervalMs(e.target.value)} className="w-36" disabled={paused}>
            {INTERVALS.map((i) => (
              <option key={i.value} value={i.value}>
                {i.label}
              </option>
            ))}
          </Select>
          <Button size="sm" onClick={() => setPaused((p) => !p)} aria-pressed={paused}>
            {paused ? <Play /> : <Pause />}
            {paused ? "Resume" : "Pause"}
          </Button>
          <Button size="icon-sm" variant="ghost" onClick={feed.refresh} aria-label="Refresh now">
            <RefreshCw />
          </Button>
        </div>
      </div>
      {feed.error && !feed.rows.length ? (
        <ErrorState error={feed.error} onRetry={feed.refresh} scopedNotFound />
      ) : feed.loading ? (
        <LoadingRows rows={8} />
      ) : rows.length === 0 ? (
        <EmptyState title="No matching requests">Requests appear here as soon as an agent calls the gateway. Filters apply to the request log on the server; the action filter applies to the rows loaded.</EmptyState>
      ) : (
        <>
          <Table>
            <thead>
              <tr>
                <Th>Time</Th>
                <Th>Project</Th>
                <Th>Agent / run</Th>
                <Th>Model</Th>
                <Th>Action</Th>
                <Th>Status</Th>
                <Th align="right">Reserved</Th>
                <Th align="right">Cost</Th>
                <Th align="right">Overhead</Th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr
                  key={r.request_id}
                  tabIndex={0}
                  onClick={() => setOpen(r.request_id)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      setOpen(r.request_id);
                    }
                  }}
                  className={cn("cursor-pointer transition-colors hover:bg-card-2/60 focus-visible:bg-card-2 focus-visible:outline-none", feed.fresh.has(r.request_id) && "bg-accent/5")}
                  aria-label={`Request ${r.request_id}`}
                >
                  <Td className="whitespace-nowrap text-muted">{formatTime(r.created_at)}</Td>
                  <Td className="max-w-40 truncate">{names.get(r.project_id) ?? <span className="font-mono text-xs">{r.project_id}</span>}</Td>
                  <Td>
                    <div className="max-w-48 truncate">{r.scope.agent_id ?? <span className="text-subtle">no agent</span>}</div>
                    <div className="max-w-48 truncate font-mono text-2xs text-subtle">{r.scope.run_id ?? ""}</div>
                  </Td>
                  <Td className="whitespace-nowrap font-mono text-xs">
                    {r.provider.forwarded_model && r.provider.requested_model && r.provider.forwarded_model !== r.provider.requested_model ? (
                      <span>
                        <span className="text-subtle line-through">{r.provider.requested_model}</span> {r.provider.forwarded_model}
                      </span>
                    ) : (
                      (r.provider.forwarded_model ?? r.provider.requested_model ?? "—")
                    )}
                  </Td>
                  <Td>
                    <ActionBadge action={r.action} />
                  </Td>
                  <Td>
                    <StatusBadge status={r.settlement.status} />
                  </Td>
                  <Td align="right" className="text-muted">{formatUsd(microsToUsd(r.reservation.reserved_micros))}</Td>
                  <Td align="right">{r.cost.actual_micros === null ? <span className="text-subtle">—</span> : formatUsd(microsToUsd(r.cost.actual_micros))}</Td>
                  <Td align="right" className="text-muted">{r.overhead_ms === null ? "—" : `${r.overhead_ms} ms`}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
          <div className="flex justify-center border-t border-line p-3">
            {feed.olderDone ? (
              <span className="text-xs text-subtle">No older requests</span>
            ) : (
              <Button size="sm" variant="ghost" onClick={feed.loadOlder} loading={feed.olderLoading}>
                Load older requests
              </Button>
            )}
          </div>
        </>
      )}
      <RequestDrawer id={open} action={feed.rows.find((r) => r.request_id === open)?.action} onClose={() => setOpen(null)} />
    </Card>
  );
}
