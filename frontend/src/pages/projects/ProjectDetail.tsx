import { useState } from "react";
import { Link } from "react-router";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, CircleCheck, CircleX, KeyRound, Plus, Trash2, TriangleAlert } from "lucide-react";
import { PageBody, PageHeader } from "@/components/layout/PageHeader";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Modal } from "@/components/ui/dialog";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { FieldHint, Input, Label } from "@/components/ui/input";
import { Dl, Segmented, Table, Tabs, TabsContent, TabsList, TabsTrigger, Td, Th, UsageBar } from "@/components/ui/controls";
import { CopyButton, StatusBadge } from "@/components/data/badges";
import { KpiCard } from "@/components/data/kpi";
import { SpendChart } from "@/components/charts/charts";
import { EmptyState, ErrorState, InlineError, LoadingRows } from "@/components/feedback/states";
import { RANGES, useTimeWindows, type RangeKey } from "@/hooks/useScope";
import { useKeys, useReconciliation, useSpend, useUsage } from "@/services/api/queries";
import { useAuth } from "@/services/auth/AuthContext";
import { can } from "@/services/auth/roles";
import { api } from "@/services/api/client";
import type { ApiKeyRow, ProjectDetail } from "@/services/api/types";
import { formatCount, formatDateTime, formatRelative, formatUsd, microsToUsd } from "@/utils/format";
import { utilisation } from "@/utils/budget";
import { PolicyForm } from "@/pages/budgets/PolicyForm";

export function ProjectDetailView({ projectId }: { projectId: string }) {
  const usage = useUsage(projectId, 1);
  const p = usage.data?.project;
  return (
    <>
      <PageHeader
        title={p?.name ?? "Project"}
        description={p ? `${p.id} · created ${formatDateTime(p.created_at)}` : undefined}
        actions={
          <>
            <Button asChild variant="ghost" size="sm">
              <Link to="/projects">
                <ArrowLeft /> All projects
              </Link>
            </Button>
            {p ? <SuspendButton project={p} /> : null}
          </>
        }
      />
      <PageBody>
        {usage.isError ? (
          <Card>
            <ErrorState error={usage.error} onRetry={() => void usage.refetch()} />
          </Card>
        ) : !p || !usage.data ? (
          <Card>
            <LoadingRows />
          </Card>
        ) : (
          <Tabs defaultValue="overview">
            <TabsList>
              <TabsTrigger value="overview">Overview</TabsTrigger>
              <TabsTrigger value="keys">API keys</TabsTrigger>
              <TabsTrigger value="policy">Policy & limits</TabsTrigger>
              <TabsTrigger value="reconciliation">Reconciliation</TabsTrigger>
            </TabsList>
            <TabsContent value="overview" className="mt-5 space-y-5">
              <Overview project={p} budgets={usage.data.budgets} />
            </TabsContent>
            <TabsContent value="keys" className="mt-5">
              <Keys projectId={p.id} />
            </TabsContent>
            <TabsContent value="policy" className="mt-5">
              <PolicyForm project={p} />
            </TabsContent>
            <TabsContent value="reconciliation" className="mt-5">
              <ReconciliationView projectId={p.id} />
            </TabsContent>
          </Tabs>
        )}
      </PageBody>
    </>
  );
}

function SuspendButton({ project }: { project: ProjectDetail }) {
  const { me } = useAuth();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const suspended = project.status === "suspended";
  const m = useMutation({
    mutationFn: () => api.patch<ProjectDetail>(`/admin/projects/${encodeURIComponent(project.id)}`, { status: suspended ? "active" : "suspended" }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["usage", project.id] });
      void qc.invalidateQueries({ queryKey: ["projects"] });
      setOpen(false);
    },
  });
  if (!can(me?.role, "admin")) return <StatusBadge status={project.status} />;
  return (
    <>
      <Button size="sm" variant={suspended ? "secondary" : "danger"} onClick={() => setOpen(true)}>
        {suspended ? "Reactivate project" : "Suspend project"}
      </Button>
      <ConfirmDialog
        open={open}
        onOpenChange={setOpen}
        title={suspended ? `Reactivate ${project.name}?` : `Suspend ${project.name}?`}
        confirmLabel={suspended ? "Reactivate" : "Suspend"}
        tone={suspended ? "primary" : "danger"}
        typeToConfirm={suspended ? undefined : project.name}
        pending={m.isPending}
        error={m.error?.message}
        onConfirm={() => m.mutate()}
      >
        {suspended ? <p>Its API keys will be able to make requests again, within its budgets.</p> : <p>Every request with this project's API keys will be refused until it is reactivated. Budgets and history are kept.</p>}
      </ConfirmDialog>
    </>
  );
}

function Overview({ project, budgets }: { project: ProjectDetail; budgets: import("@/services/api/types").Budget[] }) {
  const [range, setRange] = useState<RangeKey>("24h");
  const w = useTimeWindows(range);
  const spend = useSpend({ ...w.current, bucket: w.bucket, project_id: project.id }, { refetchInterval: 60_000 });
  const b = budgets.find((x) => x.scope_type === "project" && x.period === "total");
  const pct = utilisation(b);
  const t = spend.data?.totals;
  return (
    <>
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <KpiCard
          label="Total budget used"
          value={pct === null ? "No limit" : `${pct.toFixed(1)}%`}
          footer={pct !== null ? <UsageBar pct={pct} warnAt={project.warn_at_pct} killed={b?.status === "killed"} label="Project budget used" /> : null}
          hint={b?.limit_usd != null ? <span>{formatUsd(b.remaining_usd)} of {formatUsd(b.limit_usd + (b.extension_usd ?? 0))} left</span> : null}
        />
        <KpiCard label="Spent, all time" value={formatUsd(b?.spent_usd ?? 0)} hint={b && b.reserved_usd > 0 ? <span>{formatUsd(b.reserved_usd)} reserved</span> : null} />
        <KpiCard label={`Spend, last ${RANGES[range].label}`} value={formatUsd(t?.settled_usd ?? 0)} loading={spend.isLoading} />
        <KpiCard label="Requests, all time" value={formatCount(b?.request_count ?? 0)} />
      </div>
      <div className="flex justify-end">
        <Segmented label="Time range" value={range} onChange={setRange} options={(Object.keys(RANGES) as RangeKey[]).map((k) => ({ value: k, label: RANGES[k].label }))} />
      </div>
      {spend.data ? <SpendChart series={spend.data.series} bucket={spend.data.bucket} height={220} /> : spend.isError ? <ErrorState error={spend.error} /> : <LoadingRows />}
    </>
  );
}

function Keys({ projectId }: { projectId: string }) {
  const { me } = useAuth();
  const q = useKeys(projectId);
  const [creating, setCreating] = useState(false);
  const [revoking, setRevoking] = useState<ApiKeyRow | null>(null);
  const qc = useQueryClient();
  const revoke = useMutation({
    mutationFn: (id: string) => api.delete(`/admin/keys/${encodeURIComponent(id)}`),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["keys", projectId] });
      setRevoking(null);
    },
  });
  return (
    <Card>
      <CardHeader>
        <div>
          <CardTitle>API keys</CardTitle>
          <CardDescription>Agents authenticate with a project key. The gateway stores only a hash; a key is shown once, when it is created.</CardDescription>
        </div>
        {can(me?.role, "admin") ? (
          <Button size="sm" variant="primary" onClick={() => setCreating(true)}>
            <Plus /> New key
          </Button>
        ) : null}
      </CardHeader>
      {q.isError ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : q.isLoading ? (
        <LoadingRows rows={3} />
      ) : !q.data?.length ? (
        <EmptyState title="No keys" icon={<KeyRound />}>
          Create a key and give it to your agent as its OpenAI API key, with the gateway as its base URL.
        </EmptyState>
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>Name</Th>
              <Th>Key</Th>
              <Th>Status</Th>
              <Th>Created</Th>
              <Th>Last used</Th>
              <Th />
            </tr>
          </thead>
          <tbody>
            {q.data.map((k) => (
              <tr key={k.id}>
                <Td>{k.name || <span className="text-subtle">unnamed</span>}</Td>
                <Td>
                  <span className="font-mono text-xs">{k.key_prefix}…</span>
                  <div className="font-mono text-2xs text-subtle">{k.id}</div>
                </Td>
                <Td>
                  <StatusBadge status={k.status} />
                </Td>
                <Td className="whitespace-nowrap text-muted">{formatDateTime(k.created_at)}</Td>
                <Td className="whitespace-nowrap text-muted">{k.last_used_at ? formatRelative(k.last_used_at) : "never"}</Td>
                <Td align="right">
                  {k.status === "active" && can(me?.role, "operator") ? (
                    <Button size="sm" variant="ghost" onClick={() => setRevoking(k)} aria-label={`Revoke ${k.name || k.id}`}>
                      <Trash2 /> Revoke
                    </Button>
                  ) : null}
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
      {creating ? <CreateKeyDialog projectId={projectId} onClose={() => setCreating(false)} /> : null}
      <ConfirmDialog
        open={!!revoking}
        onOpenChange={(v) => {
          if (!v) {
            setRevoking(null);
            revoke.reset();
          }
        }}
        title={`Revoke ${revoking?.name || revoking?.id || "key"}?`}
        confirmLabel="Revoke key"
        pending={revoke.isPending}
        error={revoke.error?.message}
        onConfirm={() => revoking && revoke.mutate(revoking.id)}
      >
        <p>Agents using this key are refused from the next request. This cannot be undone: create a new key to restore access.</p>
      </ConfirmDialog>
    </Card>
  );
}

function CreateKeyDialog({ projectId, onClose }: { projectId: string; onClose: () => void }) {
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const m = useMutation({
    mutationFn: () => api.post<ApiKeyRow & { api_key: string }>(`/admin/projects/${encodeURIComponent(projectId)}/keys`, { name: name.trim() }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["keys", projectId] }),
  });
  const created = m.data;
  return (
    <Modal
      open
      onOpenChange={(v) => !v && onClose()}
      title={created ? "Copy your new key" : "New API key"}
      footer={
        created ? (
          <Button variant="primary" onClick={onClose}>
            I have stored it
          </Button>
        ) : (
          <>
            <Button variant="ghost" onClick={onClose}>
              Cancel
            </Button>
            <Button variant="primary" loading={m.isPending} onClick={() => m.mutate()}>
              Create key
            </Button>
          </>
        )
      }
    >
      {created ? (
        <div className="space-y-3">
          <p className="flex items-start gap-2 rounded-md border border-warning/30 bg-warning/10 p-3 text-[13px] text-warning">
            <TriangleAlert className="mt-0.5 size-4 shrink-0" aria-hidden /> This is the only time the key is shown. Store it in your secret manager now.
          </p>
          <div className="flex items-center gap-2 rounded-md border border-line bg-canvas p-3">
            <code className="min-w-0 flex-1 break-all font-mono text-xs text-fg">{created.api_key}</code>
            <CopyButton value={created.api_key} label="Copy key" />
          </div>
        </div>
      ) : (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            m.mutate();
          }}
        >
          <Label htmlFor="key-name">Name</Label>
          <Input id="key-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. research-agent-prod" autoFocus />
          <FieldHint>Shown in the console and the audit log. The key itself is generated by the gateway.</FieldHint>
          {m.error ? <InlineError>{m.error.message}</InlineError> : null}
        </form>
      )}
    </Modal>
  );
}

function ReconciliationView({ projectId }: { projectId: string }) {
  const q = useReconciliation(projectId);
  const d = q.data;
  return (
    <Card>
      <CardHeader>
        <div>
          <CardTitle>Ledger reconciliation</CardTitle>
          <CardDescription>Checks that the project's budget counters equal the sum of its request log, and lists reservations still open.</CardDescription>
        </div>
        <Button size="sm" variant="ghost" onClick={() => void q.refetch()} loading={q.isFetching}>
          Check again
        </Button>
      </CardHeader>
      {q.isError ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : !d ? (
        <LoadingRows rows={4} />
      ) : (
        <CardContent className="space-y-5">
          <div className={`flex items-center gap-2 text-sm font-medium ${d.consistent ? "text-success" : "text-danger"}`} role="status">
            {d.consistent ? <CircleCheck className="size-5" /> : <CircleX className="size-5" />}
            {d.consistent ? "Budget counters match the request log" : "Budget counters do not match the request log"}
          </div>
          <Dl
            items={[
              ["Project spent (counter)", formatUsd(microsToUsd(d.project_spent_micros))],
              ["Project reserved (counter)", formatUsd(microsToUsd(d.project_reserved_micros))],
              ["Held reservations", formatCount(d.held_reservations)],
              ["Reservations by status", Object.entries(d.reservations_by_status ?? {}).map(([k, v]) => `${k}: ${formatCount(v.count)}`).join(" · ") || "none"],
            ]}
          />
          {d.requests?.length ? (
            <Table>
              <thead>
                <tr>
                  <Th>Status</Th>
                  <Th>Usage source</Th>
                  <Th align="right">Requests</Th>
                  <Th align="right">Actual</Th>
                  <Th align="right">Overage</Th>
                </tr>
              </thead>
              <tbody>
                {d.requests.map((r, i) => (
                  <tr key={i}>
                    <Td>
                      <StatusBadge status={r.status} />
                    </Td>
                    <Td>{r.usage_source ?? <span className="text-subtle">none</span>}</Td>
                    <Td align="right">{formatCount(r.count)}</Td>
                    <Td align="right">{formatUsd(microsToUsd(r.actual_micros))}</Td>
                    <Td align="right">{r.overage_micros ? formatUsd(microsToUsd(r.overage_micros)) : "—"}</Td>
                  </tr>
                ))}
              </tbody>
            </Table>
          ) : null}
          <Badge>Read-only check · nothing is changed</Badge>
        </CardContent>
      )}
    </Card>
  );
}
