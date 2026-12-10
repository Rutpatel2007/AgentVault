import { useState } from "react";
import { useSearchParams } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bell, Check, Hand, Hourglass, Plus, Send, Trash2, X } from "lucide-react";
import { PageBody, PageHeader } from "@/components/layout/PageHeader";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Modal } from "@/components/ui/dialog";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { FieldHint, Input, Label } from "@/components/ui/input";
import { Checkbox, Select, Table, Tabs, TabsContent, TabsList, TabsTrigger, Td, Th, Textarea } from "@/components/ui/controls";
import { ActionBadge, StatusBadge } from "@/components/data/badges";
import { EmptyState, ErrorState, InlineError, LoadingRows, PermissionState } from "@/components/feedback/states";
import { useHeldRuns, usePendingApprovals } from "@/hooks/useAttention";
import { useVisibleProjects } from "@/hooks/useScope";
import { useChannels, useDeliveries, useMonitor } from "@/services/api/queries";
import { useAuth } from "@/services/auth/AuthContext";
import { can } from "@/services/auth/roles";
import { api } from "@/services/api/client";
import type { ApprovalSummary, Channel, HeldRunSummary } from "@/services/api/types";
import { formatDateTime, formatRelative, formatTime, formatUsd } from "@/utils/format";

export function AlertsPage() {
  const { me } = useAuth();
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") ?? "approvals";
  const scoped = !!me?.project_ids;
  const approvals = usePendingApprovals(!scoped);
  const held = useHeldRuns(!scoped);
  const admin = can(me?.role, "admin");
  return (
    <>
      <PageHeader title="Alerts" description="What is waiting for a person, what the firewall refused, and where notifications go." />
      <PageBody>
        <Tabs value={tab} onValueChange={(v) => setParams({ tab: v }, { replace: true })}>
          <TabsList>
            <TabsTrigger value="approvals">Approvals {approvals.data?.length ? <Badge tone="warning" className="ml-1.5">{approvals.data.length}</Badge> : null}</TabsTrigger>
            <TabsTrigger value="held">Held runs {held.data?.length ? <Badge tone="warning" className="ml-1.5">{held.data.length}</Badge> : null}</TabsTrigger>
            <TabsTrigger value="refused">Refused requests</TabsTrigger>
            {admin ? <TabsTrigger value="channels">Notification channels</TabsTrigger> : null}
            {admin ? <TabsTrigger value="deliveries">Delivery log</TabsTrigger> : null}
          </TabsList>
          <TabsContent value="approvals" className="mt-5">
            {scoped ? <ScopedNote /> : <Approvals q={approvals} />}
          </TabsContent>
          <TabsContent value="held" className="mt-5">
            {scoped ? <ScopedNote /> : <HeldRuns q={held} />}
          </TabsContent>
          <TabsContent value="refused" className="mt-5">
            <Refused />
          </TabsContent>
          {admin ? (
            <TabsContent value="channels" className="mt-5">
              <Channels />
            </TabsContent>
          ) : null}
          {admin ? (
            <TabsContent value="deliveries" className="mt-5">
              <Deliveries />
            </TabsContent>
          ) : null}
        </Tabs>
      </PageBody>
    </>
  );
}

function ScopedNote() {
  return (
    <Card>
      <PermissionState>This list spans every project. Operators limited to specific projects cannot open it in this backend version.</PermissionState>
    </Card>
  );
}

function Approvals({ q }: { q: ReturnType<typeof usePendingApprovals> }) {
  const { me } = useAuth();
  const { all } = useVisibleProjects();
  const names = new Map(all.map((p) => [p.id, p.name]));
  const [deciding, setDeciding] = useState<{ a: ApprovalSummary; approve: boolean } | null>(null);
  const decided = useQuery({
    queryKey: ["approvals", "decided"],
    queryFn: async ({ signal }) => {
      const parts = await Promise.all(
        ["approved", "rejected", "expired"].map((status) => api.get<{ approvals: ApprovalSummary[] }>("/admin/approvals", { signal, query: { status, limit: 20 } })),
      );
      return parts
        .flatMap((p) => p.approvals)
        .sort((a, b) => ((a.decided_at ?? a.created_at) < (b.decided_at ?? b.created_at) ? 1 : -1))
        .slice(0, 30);
    },
  });
  return (
    <div className="space-y-5">
      <Card>
        <CardHeader>
          <div>
            <CardTitle>Pending budget approvals</CardTitle>
            <CardDescription>A budget hit its limit under the HOLD policy. Approving grants a temporary extension; the held agent can retry.</CardDescription>
          </div>
        </CardHeader>
        {q.isError ? (
          <ErrorState error={q.error} onRetry={() => void q.refetch()} scopedNotFound />
        ) : q.isLoading ? (
          <LoadingRows rows={3} />
        ) : !q.data?.length ? (
          <EmptyState title="Nothing waiting" icon={<Hand />}>
            No budget is waiting for an approval.
          </EmptyState>
        ) : (
          <Table>
            <thead>
              <tr>
                <Th>Requested</Th>
                <Th>Project</Th>
                <Th>Scope</Th>
                <Th>Requested by</Th>
                <Th align="right">Spent / limit</Th>
                <Th align="right">Suggested</Th>
                <Th>Expires</Th>
                <Th />
              </tr>
            </thead>
            <tbody>
              {q.data.map((a) => (
                <tr key={a.id}>
                  <Td className="whitespace-nowrap text-muted">{formatRelative(a.created_at)}</Td>
                  <Td>{names.get(a.project_id) ?? a.project_id}</Td>
                  <Td>
                    <Badge>{a.scope_type}</Badge> <span className="whitespace-nowrap font-mono text-xs">{a.scope_key}</span>
                    <div className="text-2xs text-subtle">{a.period}</div>
                  </Td>
                  <Td className="text-xs">
                    {a.requested_by?.agent_id ?? "—"}
                    <div className="font-mono text-2xs text-subtle">{a.requested_by?.run_id ?? ""}</div>
                  </Td>
                  <Td align="right">
                    {formatUsd(a.spent_usd)} / {formatUsd(a.limit_usd)}
                    {a.projected_usd !== null ? <div className="text-2xs text-subtle">would reach {formatUsd(a.projected_usd)}</div> : null}
                  </Td>
                  <Td align="right">{formatUsd(a.suggested_usd)}</Td>
                  <Td className="whitespace-nowrap text-muted">{a.expires_at ? formatDateTime(a.expires_at) : "never"}</Td>
                  <Td align="right">
                    {can(me?.role, "operator") ? (
                      <div className="flex justify-end gap-1">
                        <Button size="sm" variant="primary" onClick={() => setDeciding({ a, approve: true })}>
                          <Check /> Approve
                        </Button>
                        <Button size="sm" variant="ghost" onClick={() => setDeciding({ a, approve: false })}>
                          <X /> Reject
                        </Button>
                      </div>
                    ) : null}
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>
      <Card>
        <CardHeader>
          <div>
            <CardTitle>Recently decided</CardTitle>
          </div>
        </CardHeader>
        {decided.isError ? (
          <ErrorState error={decided.error} scopedNotFound />
        ) : !decided.data ? (
          <LoadingRows rows={2} />
        ) : decided.data.length === 0 ? (
          <EmptyState title="No decisions yet" />
        ) : (
          <Table>
            <thead>
              <tr>
                <Th>Decided</Th>
                <Th>Project</Th>
                <Th>Scope</Th>
                <Th>Status</Th>
                <Th align="right">Granted</Th>
                <Th>By</Th>
                <Th>Note</Th>
              </tr>
            </thead>
            <tbody>
              {decided.data.map((a) => (
                <tr key={a.id}>
                  <Td className="whitespace-nowrap text-muted">{formatDateTime(a.decided_at ?? a.created_at)}</Td>
                  <Td>{names.get(a.project_id) ?? a.project_id}</Td>
                  <Td className="font-mono text-xs">
                    {a.scope_type} {a.scope_key}
                  </Td>
                  <Td>
                    <StatusBadge status={a.status} />
                  </Td>
                  <Td align="right">{a.granted_usd ? formatUsd(a.granted_usd) : "—"}</Td>
                  <Td className="text-muted">{a.decided_by ?? "—"}</Td>
                  <Td className="max-w-56 truncate text-muted">{a.decision_note ?? ""}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>
      {deciding ? <DecideDialog a={deciding.a} approve={deciding.approve} onClose={() => setDeciding(null)} /> : null}
    </div>
  );
}

function DecideDialog({ a, approve, onClose }: { a: ApprovalSummary; approve: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const [amount, setAmount] = useState(a.suggested_usd ? String(a.suggested_usd) : "");
  const [ttl, setTtl] = useState("");
  const [note, setNote] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const m = useMutation({
    mutationFn: (body: Record<string, unknown>) => api.post(`/admin/approvals/${encodeURIComponent(a.id)}/${approve ? "approve" : "reject"}`, body),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["approvals"] });
      void qc.invalidateQueries({ queryKey: ["usage"] });
      onClose();
    },
  });
  const submit = () => {
    setErr(null);
    const body: Record<string, unknown> = {};
    if (note.trim()) body.note = note.trim();
    if (approve) {
      if (amount.trim()) {
        const v = Number(amount);
        if (!(v > 0)) return setErr("The extension must be an amount above zero.");
        body.amount_usd = v;
      }
      if (ttl.trim()) {
        const s = Number(ttl);
        if (!Number.isInteger(s) || s <= 0) return setErr("The duration is a whole number of seconds.");
        body.ttl_s = s;
      }
    }
    m.mutate(body);
  };
  return (
    <Modal
      open
      onOpenChange={(v) => !v && onClose()}
      title={approve ? "Approve a budget extension" : "Reject this request"}
      description={`${a.scope_type} ${a.scope_key} · spent ${formatUsd(a.spent_usd)} of ${formatUsd(a.limit_usd)}`}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant={approve ? "primary" : "danger"} onClick={submit} loading={m.isPending}>
            {approve ? `Approve ${amount ? formatUsd(Number(amount)) : "suggested amount"}` : "Reject"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        {a.reason?.message ? <p className="rounded-md border border-line bg-card-2/60 p-3 text-[13px] text-muted">{a.reason.message}</p> : null}
        {approve ? (
          <>
            <div>
              <Label htmlFor="ap-amount">Extension (USD)</Label>
              <Input id="ap-amount" inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} placeholder="Suggested amount" />
              <FieldHint>Added on top of the limit, temporarily. Capped by the project's maximum extension, if set.</FieldHint>
            </div>
            <div>
              <Label htmlFor="ap-ttl">Valid for (seconds)</Label>
              <Input id="ap-ttl" inputMode="numeric" value={ttl} onChange={(e) => setTtl(e.target.value)} placeholder="Until the budget window ends" />
            </div>
          </>
        ) : (
          <p className="text-[13px] text-muted">The scope stays at its limit; the held agent keeps being refused.</p>
        )}
        <div>
          <Label htmlFor="ap-note">Note for the audit log</Label>
          <Textarea id="ap-note" value={note} onChange={(e) => setNote(e.target.value)} maxLength={2000} rows={2} />
        </div>
        {err ? <InlineError>{err}</InlineError> : null}
        {m.error ? <InlineError>{m.error.message}</InlineError> : null}
      </div>
    </Modal>
  );
}

function HeldRuns({ q }: { q: ReturnType<typeof useHeldRuns> }) {
  const { me } = useAuth();
  const { all } = useVisibleProjects();
  const names = new Map(all.map((p) => [p.id, p.name]));
  const [resolving, setResolving] = useState<HeldRunSummary | null>(null);
  return (
    <Card>
      <CardHeader>
        <div>
          <CardTitle>Runs held by the Digital Twin</CardTitle>
          <CardDescription>No plan met the project's twin policy, so the run's budget is held at zero until a person approves a plan or rejects the run.</CardDescription>
        </div>
      </CardHeader>
      {q.isError ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} scopedNotFound />
      ) : q.isLoading ? (
        <LoadingRows rows={3} />
      ) : !q.data?.length ? (
        <EmptyState title="No held runs" icon={<Hourglass />} />
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>Held</Th>
              <Th>Project</Th>
              <Th>Run</Th>
              <Th>Task</Th>
              <Th />
            </tr>
          </thead>
          <tbody>
            {q.data.map((h) => (
              <tr key={`${h.project_id}/${h.run_id}`}>
                <Td className="whitespace-nowrap text-muted">{formatRelative(h.created_at)}</Td>
                <Td>{names.get(h.project_id) ?? h.project_id}</Td>
                <Td className="font-mono text-xs">{h.run_id}</Td>
                <Td className="max-w-80 truncate text-muted">{h.task?.description ?? "—"}</Td>
                <Td align="right">
                  {can(me?.role, "operator") ? (
                    <Button size="sm" onClick={() => setResolving(h)}>
                      Review
                    </Button>
                  ) : null}
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
      {resolving ? <ResolveDialog h={resolving} onClose={() => setResolving(null)} /> : null}
    </Card>
  );
}

function ResolveDialog({ h, onClose }: { h: HeldRunSummary; onClose: () => void }) {
  const qc = useQueryClient();
  const plans = h.plans ?? [];
  const [plan, setPlan] = useState(plans[0]?.plan_name ?? "");
  const [note, setNote] = useState("");
  const [rejecting, setRejecting] = useState(false);
  const m = useMutation({
    mutationFn: (body: Record<string, unknown>) => api.post(`/admin/projects/${encodeURIComponent(h.project_id)}/runs/${encodeURIComponent(h.run_id)}/resolve`, body),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["held-runs"] });
      onClose();
    },
  });
  return (
    <Modal
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Held run ${h.run_id}`}
      description={h.selection?.explanation ?? "No plan met the twin policy."}
      className="max-w-2xl"
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="danger" onClick={() => setRejecting(true)}>
            Reject run
          </Button>
          <Button variant="primary" disabled={!plan} loading={m.isPending && !rejecting} onClick={() => m.mutate({ decision: "approve_plan", plan_name: plan, note: note.trim() || undefined })}>
            Approve plan
          </Button>
        </>
      }
    >
      <div className="space-y-4 text-[13px]">
        {h.task?.description ? <p className="text-muted">{h.task.description}</p> : null}
        <fieldset className="space-y-2">
          <legend className="mb-1 text-[13px] font-medium text-fg">Plan to run (predictions are SIMULATED)</legend>
          {plans.map((p) => (
            <label key={p.plan_name} className="flex cursor-pointer items-start gap-3 rounded-md border border-line p-3 hover:border-line-strong has-[:checked]:border-accent">
              <input type="radio" name="plan" value={p.plan_name} checked={plan === p.plan_name} onChange={() => setPlan(p.plan_name)} className="mt-1 accent-[var(--color-accent)]" />
              <span className="min-w-0 flex-1">
                <span className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-medium text-fg">{p.plan_name}</span>
                  <span className="tabular-nums text-fg">
                    {formatUsd(p.predicted_usd)} <span className="text-xs text-muted">(up to {formatUsd(p.upper_usd)})</span>
                  </span>
                </span>
                <span className="font-mono text-2xs text-muted">{p.model}</span>
                {p.twin_policy?.rejections?.length ? <span className="mt-1 block text-xs text-warning">Policy: {p.twin_policy.rejections.join("; ")}</span> : null}
                {p.gateway_policy && !p.gateway_policy.fits ? <span className="mt-1 block text-xs text-danger">Gateway: {p.gateway_policy.problems.join("; ")}</span> : null}
              </span>
            </label>
          ))}
        </fieldset>
        <p className="text-xs text-muted">The gateway re-checks the plan now (priced, allowed model, fits the project's remaining money). Overriding the twin's soft policy is recorded in the audit log.</p>
        <div>
          <Label htmlFor="hr-note">Note</Label>
          <Textarea id="hr-note" value={note} onChange={(e) => setNote(e.target.value)} rows={2} maxLength={2000} />
        </div>
        {m.error ? <InlineError>{m.error.message}</InlineError> : null}
      </div>
      <ConfirmDialog
        open={rejecting}
        onOpenChange={setRejecting}
        title="Reject this run?"
        confirmLabel="Reject run"
        pending={m.isPending}
        onConfirm={() => m.mutate({ decision: "reject", note: note.trim() || undefined })}
      >
        <p>The run's budget is killed: every request in it is refused.</p>
      </ConfirmDialog>
    </Modal>
  );
}

function Refused() {
  const { selected, projectId } = useVisibleProjects();
  const ids = new Set(selected.map((p) => p.id));
  const block = useMonitor({ project_id: projectId === "all" ? undefined : projectId, decision: "BLOCK", limit: 50 }, { refetchInterval: 30_000 });
  const hold = useMonitor({ project_id: projectId === "all" ? undefined : projectId, decision: "HOLD", limit: 50 }, { refetchInterval: 30_000 });
  const rows = [...(block.data?.requests ?? []), ...(hold.data?.requests ?? [])].filter((r) => ids.has(r.project_id)).sort((a, b) => (a.created_at < b.created_at ? 1 : -1)).slice(0, 60);
  const names = new Map(selected.map((p) => [p.id, p.name]));
  const err = block.error ?? hold.error;
  return (
    <Card>
      <CardHeader>
        <div>
          <CardTitle>Refused before the provider</CardTitle>
          <CardDescription>The latest throttled, held and blocked requests. No money reached the provider for these.</CardDescription>
        </div>
      </CardHeader>
      {err ? (
        <ErrorState error={err} scopedNotFound />
      ) : block.isLoading || hold.isLoading ? (
        <LoadingRows />
      ) : rows.length === 0 ? (
        <EmptyState title="Nothing refused recently" />
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>Time</Th>
              <Th>Project</Th>
              <Th>Agent / run</Th>
              <Th>Action</Th>
              <Th>Reason</Th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const reason = r.decision.reasons?.find((x) => ["BLOCK", "HOLD", "THROTTLE"].includes(x.action)) ?? r.decision.reasons?.[0];
              return (
                <tr key={r.request_id}>
                  <Td className="whitespace-nowrap text-muted">{formatTime(r.created_at)}</Td>
                  <Td>{names.get(r.project_id) ?? r.project_id}</Td>
                  <Td>
                    <div className="max-w-40 truncate">{r.scope.agent_id ?? "—"}</div>
                    <div className="max-w-40 truncate font-mono text-2xs text-subtle">{r.scope.run_id ?? ""}</div>
                  </Td>
                  <Td>
                    <ActionBadge action={r.action} />
                  </Td>
                  <Td className="max-w-md text-xs text-muted">{reason?.message ?? "—"}</Td>
                </tr>
              );
            })}
          </tbody>
        </Table>
      )}
    </Card>
  );
}

function Channels() {
  const q = useChannels(true);
  const qc = useQueryClient();
  const [creating, setCreating] = useState(false);
  const [removing, setRemoving] = useState<Channel | null>(null);
  const toggle = useMutation({
    mutationFn: (c: Channel) => api.patch(`/admin/notifications/channels/${encodeURIComponent(c.id)}`, { enabled: !c.enabled }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["channels"] }),
  });
  const test = useMutation({
    mutationFn: (c: Channel) => api.post<Record<string, unknown>>(`/admin/notifications/channels/${encodeURIComponent(c.id)}/test`),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["deliveries"] }),
  });
  const remove = useMutation({
    mutationFn: (c: Channel) => api.delete(`/admin/notifications/channels/${encodeURIComponent(c.id)}`),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["channels"] });
      setRemoving(null);
    },
  });
  return (
    <Card>
      <CardHeader>
        <div>
          <CardTitle>Notification channels</CardTitle>
          <CardDescription>Slack incoming webhooks or signed HTTPS webhooks. The full URL is never shown again after it is saved.</CardDescription>
        </div>
        <Button size="sm" variant="primary" onClick={() => setCreating(true)}>
          <Plus /> Add channel
        </Button>
      </CardHeader>
      {q.isError ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : !q.data ? (
        <LoadingRows rows={3} />
      ) : q.data.channels.length === 0 ? (
        <EmptyState title="No channels" icon={<Bell />}>
          Add a Slack or webhook channel to be told about approvals, held runs, blocks and budget warnings.
        </EmptyState>
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>Name</Th>
              <Th>Kind</Th>
              <Th>Destination</Th>
              <Th>Events</Th>
              <Th>Status</Th>
              <Th />
            </tr>
          </thead>
          <tbody>
            {q.data.channels.map((c) => (
              <tr key={c.id}>
                <Td className="font-medium">{c.name}</Td>
                <Td>
                  <Badge>{c.kind}</Badge>
                  {c.signed ? <Badge tone="success" className="ml-1">signed</Badge> : null}
                </Td>
                <Td className="font-mono text-xs text-muted">{c.destination_host}</Td>
                <Td className="max-w-64 text-2xs text-muted">{c.events.join(", ")}</Td>
                <Td>{c.enabled ? <Badge tone="success">enabled</Badge> : <Badge>disabled</Badge>}</Td>
                <Td align="right">
                  <div className="flex justify-end gap-1">
                    <Button size="sm" variant="ghost" onClick={() => test.mutate(c)} loading={test.isPending && test.variables?.id === c.id}>
                      <Send /> Test
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => toggle.mutate(c)}>
                      {c.enabled ? "Disable" : "Enable"}
                    </Button>
                    <Button size="icon-sm" variant="ghost" onClick={() => setRemoving(c)} aria-label={`Delete ${c.name}`}>
                      <Trash2 />
                    </Button>
                  </div>
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
      {test.data ? (
        <CardContent>
          <p className="text-[13px] text-muted">Test notification queued. Its delivery result appears in the delivery log.</p>
        </CardContent>
      ) : null}
      {test.error || toggle.error ? (
        <CardContent>
          <InlineError>{(test.error ?? toggle.error)!.message}</InlineError>
        </CardContent>
      ) : null}
      {creating && q.data ? <NewChannel events={q.data.events} onClose={() => setCreating(false)} /> : null}
      <ConfirmDialog
        open={!!removing}
        onOpenChange={(v) => !v && setRemoving(null)}
        title={`Delete ${removing?.name ?? "channel"}?`}
        confirmLabel="Delete channel"
        pending={remove.isPending}
        error={remove.error?.message}
        onConfirm={() => removing && remove.mutate(removing)}
      >
        <p>Notifications stop going to {removing?.destination_host}. Its delivery history is removed too.</p>
      </ConfirmDialog>
    </Card>
  );
}

function NewChannel({ events, onClose }: { events: string[]; onClose: () => void }) {
  const qc = useQueryClient();
  const { all } = useVisibleProjects();
  const [name, setName] = useState("");
  const [kind, setKind] = useState<"slack" | "webhook">("slack");
  const [url, setUrl] = useState("");
  const [project, setProject] = useState("");
  const [chosen, setChosen] = useState<string[]>(events.filter((e) => e !== "test"));
  const m = useMutation({
    mutationFn: () => api.post<Channel>("/admin/notifications/channels", { name: name.trim(), kind, url: url.trim(), project_id: project || null, events: chosen }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["channels"] });
      onClose();
    },
  });
  return (
    <Modal
      open
      onOpenChange={(v) => !v && onClose()}
      title="Add a notification channel"
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" loading={m.isPending} disabled={!name.trim() || url.trim().length < 8 || !chosen.length} onClick={() => m.mutate()}>
            Add channel
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <div>
          <Label htmlFor="ch-name">Name</Label>
          <Input id="ch-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. #ai-spend-alerts" />
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <div>
            <Label htmlFor="ch-kind">Kind</Label>
            <Select id="ch-kind" value={kind} onChange={(e) => setKind(e.target.value as "slack" | "webhook")} className="w-full">
              <option value="slack">Slack incoming webhook</option>
              <option value="webhook">HTTPS webhook (signed)</option>
            </Select>
          </div>
          <div>
            <Label htmlFor="ch-project">Project</Label>
            <Select id="ch-project" value={project} onChange={(e) => setProject(e.target.value)} className="w-full">
              <option value="">Every project</option>
              {all.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </Select>
          </div>
        </div>
        <div>
          <Label htmlFor="ch-url">URL</Label>
          <Input id="ch-url" type="url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://hooks.slack.com/services/…" autoComplete="off" />
          <FieldHint>Stored on the gateway; the console only shows its host afterwards.</FieldHint>
        </div>
        <fieldset>
          <legend className="mb-2 text-[13px] font-medium text-fg">Events</legend>
          <div className="grid gap-2 sm:grid-cols-2">
            {events
              .filter((e) => e !== "test")
              .map((e) => (
                <Checkbox key={e} id={`ev-${e}`} checked={chosen.includes(e)} onChange={(v) => setChosen((c) => (v ? [...c, e] : c.filter((x) => x !== e)))} label={<span className="font-mono text-xs">{e}</span>} />
              ))}
          </div>
        </fieldset>
        {m.error ? <InlineError>{m.error.message}</InlineError> : null}
      </div>
    </Modal>
  );
}

function Deliveries() {
  const q = useDeliveries(true);
  return (
    <Card>
      <CardHeader>
        <div>
          <CardTitle>Delivery log</CardTitle>
          <CardDescription>Notifications the gateway sent or is retrying, newest first.</CardDescription>
        </div>
      </CardHeader>
      {q.isError ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : !q.data ? (
        <LoadingRows />
      ) : q.data.length === 0 ? (
        <EmptyState title="Nothing sent yet" />
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>Created</Th>
              <Th>Event</Th>
              <Th>Status</Th>
              <Th align="right">Attempts</Th>
              <Th>Delivered</Th>
              <Th>Last error</Th>
            </tr>
          </thead>
          <tbody>
            {q.data.map((n) => (
              <tr key={n.id}>
                <Td className="whitespace-nowrap text-muted">{formatDateTime(n.created_at)}</Td>
                <Td className="font-mono text-xs">{n.event}</Td>
                <Td>
                  <StatusBadge status={n.status} />
                </Td>
                <Td align="right">{n.attempts}</Td>
                <Td className="whitespace-nowrap text-muted">{n.delivered_at ? formatDateTime(n.delivered_at) : "—"}</Td>
                <Td className="max-w-72 truncate text-xs text-danger">{n.last_error ?? ""}</Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
    </Card>
  );
}
