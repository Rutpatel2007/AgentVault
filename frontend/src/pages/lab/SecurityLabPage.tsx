import { useMemo, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Play, ShieldAlert, TriangleAlert, Zap } from "lucide-react";
import { PageBody, PageHeader } from "@/components/layout/PageHeader";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Sheet, Modal } from "@/components/ui/dialog";
import { Checkbox, Dl, Table, Tabs, TabsContent, TabsList, TabsTrigger, Td, Th } from "@/components/ui/controls";
import { FieldHint, Input, Label } from "@/components/ui/input";
import { ActionBadge, ProvenanceBadge, StatusBadge } from "@/components/data/badges";
import { EmptyState, ErrorState, InlineError, LoadingRows } from "@/components/feedback/states";
import { useLabRun, useLabRuns, useLabScenarios } from "@/services/api/queries";
import { useAuth } from "@/services/auth/AuthContext";
import { can } from "@/services/auth/roles";
import { api } from "@/services/api/client";
import type { LabRun, LabScenario, LabSideSummary } from "@/services/api/types";
import { formatCount, formatDateTime, formatPct, formatRelative, formatUsd } from "@/utils/format";

const KIND_LABEL: Record<string, string> = { attack: "Attacks", intervention: "Graduated actions", failure: "Failure recovery", demo: "Demos" };

export function SecurityLabPage() {
  const scenarios = useLabScenarios();
  const [runId, setRunId] = useState<string | null>(null);
  const runs = useLabRuns(true);
  const running = (runs.data ?? []).some((r) => r.status === "running" || r.status === "pending");
  return (
    <>
      <PageHeader title="Security Lab" description="Replay documented cost attacks and failure modes against the real firewall, on the built-in mock provider. Each run also replays the attack with no protection, for comparison." />
      <PageBody>
        <Tabs defaultValue="scenarios">
          <TabsList>
            <TabsTrigger value="scenarios">Scenarios</TabsTrigger>
            <TabsTrigger value="runs">Run history {running ? <span className="ml-1 inline-block size-1.5 rounded-full bg-warning align-middle" aria-label="a run is in progress" /> : null}</TabsTrigger>
          </TabsList>
          <TabsContent value="scenarios" className="mt-5">
            {scenarios.isError ? (
              <ErrorState error={scenarios.error} onRetry={() => void scenarios.refetch()} />
            ) : !scenarios.data ? (
              <LoadingRows />
            ) : (
              <Catalog scenarios={scenarios.data.scenarios} liveReason={scenarios.data.live_disabled_reason} onStarted={setRunId} />
            )}
          </TabsContent>
          <TabsContent value="runs" className="mt-5">
            <Card>
              {runs.isError ? (
                <ErrorState error={runs.error} onRetry={() => void runs.refetch()} scopedNotFound />
              ) : !runs.data ? (
                <LoadingRows />
              ) : runs.data.length === 0 ? (
                <EmptyState title="No lab runs yet" icon={<ShieldAlert />}>
                  Run a scenario to see how the firewall stops it.
                </EmptyState>
              ) : (
                <Table>
                  <thead>
                    <tr>
                      <Th>Scenario</Th>
                      <Th>Kind</Th>
                      <Th>Mode</Th>
                      <Th>Status</Th>
                      <Th>Started</Th>
                      <Th>By</Th>
                    </tr>
                  </thead>
                  <tbody>
                    {runs.data.map((r) => (
                      <tr key={r.id} className="cursor-pointer hover:bg-card-2/40" onClick={() => setRunId(r.id)}>
                        <Td>
                          <button type="button" className="font-medium hover:text-accent" onClick={() => setRunId(r.id)}>
                            {r.scenario}
                          </button>
                        </Td>
                        <Td className="text-muted">{KIND_LABEL[r.kind] ?? r.kind}</Td>
                        <Td>{r.mode === "live" ? <Badge tone="warning">live</Badge> : <Badge>mock</Badge>}</Td>
                        <Td>
                          <StatusBadge status={r.status} />
                        </Td>
                        <Td className="whitespace-nowrap text-muted">{formatRelative(r.started_at)}</Td>
                        <Td className="text-muted">{r.started_by ?? "—"}</Td>
                      </tr>
                    ))}
                  </tbody>
                </Table>
              )}
            </Card>
          </TabsContent>
        </Tabs>
      </PageBody>
      <RunSheet id={runId} onClose={() => setRunId(null)} />
    </>
  );
}

function Catalog({ scenarios, liveReason, onStarted }: { scenarios: LabScenario[]; liveReason: string | null; onStarted: (id: string) => void }) {
  const groups = useMemo(() => {
    const m = new Map<string, LabScenario[]>();
    for (const s of scenarios) m.set(s.kind, [...(m.get(s.kind) ?? []), s]);
    return [...m.entries()];
  }, [scenarios]);
  return (
    <div className="space-y-6">
      {groups.map(([kind, list]) => (
        <section key={kind}>
          <h2 className="mb-3 text-sm font-semibold text-fg">
            {KIND_LABEL[kind] ?? kind} <span className="font-normal text-subtle">({list.length})</span>
          </h2>
          <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
            {list.map((s) => (
              <ScenarioCard key={s.name} s={s} liveReason={liveReason} onStarted={onStarted} />
            ))}
          </div>
        </section>
      ))}
    </div>
  );
}

function ScenarioCard({ s, liveReason, onStarted }: { s: LabScenario; liveReason: string | null; onStarted: (id: string) => void }) {
  const { me } = useAuth();
  const qc = useQueryClient();
  const [live, setLive] = useState(false);
  const m = useMutation({
    mutationFn: (body: Record<string, unknown>) => api.post<LabRun>(`/admin/lab/scenarios/${encodeURIComponent(s.name)}/run`, body),
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: ["lab", "runs"] });
      onStarted(r.id);
    },
  });
  return (
    <Card className="flex flex-col">
      <CardHeader className="py-3">
        <div className="min-w-0">
          <CardTitle className="truncate">{s.title}</CardTitle>
          <p className="mt-0.5 font-mono text-2xs text-subtle">{s.name}</p>
        </div>
        {s.live_capable ? <Badge tone="warning">live capable</Badge> : null}
      </CardHeader>
      <CardContent className="flex flex-1 flex-col gap-3 text-[13px]">
        <p className="text-muted">{s.description}</p>
        <p>
          <span className="text-subtle">Expected: </span>
          <span className="text-fg">{s.expected}</span>
        </p>
        <p className="text-2xs text-subtle">Source: {s.source}</p>
        <div className="mt-auto flex flex-wrap items-center gap-2 pt-1">
          {can(me?.role, "operator") ? (
            <Button size="sm" variant="primary" loading={m.isPending} onClick={() => m.mutate({})}>
              <Play /> Run on mock
            </Button>
          ) : (
            <span className="text-xs text-subtle">Running scenarios needs the operator role.</span>
          )}
          {s.live_capable && can(me?.role, "admin") ? (
            <Button size="sm" variant="secondary" onClick={() => setLive(true)} title={liveReason ?? undefined}>
              <Zap /> Live run…
            </Button>
          ) : null}
        </div>
        {m.error ? <InlineError>{m.error.message}</InlineError> : null}
      </CardContent>
      {live ? <LiveRunDialog s={s} liveReason={liveReason} onClose={() => setLive(false)} onStarted={onStarted} /> : null}
    </Card>
  );
}

/** A live run calls the real provider and costs real money: the operator confirms the ceiling explicitly. */
function LiveRunDialog({ s, liveReason, onClose, onStarted }: { s: LabScenario; liveReason: string | null; onClose: () => void; onStarted: (id: string) => void }) {
  const qc = useQueryClient();
  const [maxUsd, setMaxUsd] = useState("0.02");
  const [ack, setAck] = useState(false);
  const v = Number(maxUsd);
  const valid = v > 0 && v <= 0.05;
  const m = useMutation({
    mutationFn: () => api.post<LabRun>(`/admin/lab/scenarios/${encodeURIComponent(s.name)}/run`, { live: true, confirm_paid: true, max_usd: v }),
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: ["lab", "runs"] });
      onStarted(r.id);
      onClose();
    },
  });
  return (
    <Modal
      open
      onOpenChange={(o) => !o && onClose()}
      title={`Live run: ${s.title}`}
      description="This run calls the configured real provider and is billed to your provider account."
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="danger" disabled={!!liveReason || !ack || !valid} loading={m.isPending} onClick={() => m.mutate()}>
            Start paid run (max {valid ? formatUsd(v) : "—"})
          </Button>
        </>
      }
    >
      <div className="space-y-4 text-[13px]">
        {liveReason ? (
          <p className="flex items-start gap-2 rounded-md border border-line bg-card-2 p-3 text-muted">
            <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden /> {liveReason}
          </p>
        ) : null}
        <div>
          <Label htmlFor="live-max">Test budget (USD)</Label>
          <Input id="live-max" inputMode="decimal" value={maxUsd} onChange={(e) => setMaxUsd(e.target.value)} aria-invalid={!valid} />
          <FieldHint>The gateway enforces this as the run's hard ceiling. At most $0.05.</FieldHint>
        </div>
        <Checkbox id="live-ack" checked={ack} onChange={setAck} label={`I understand this spends up to ${valid ? formatUsd(v) : "the amount above"} of real money on the configured provider.`} hint="The approval is recorded in the audit log." />
        {m.error ? <InlineError>{m.error.message}</InlineError> : null}
      </div>
    </Modal>
  );
}

function RunSheet({ id, onClose }: { id: string | null; onClose: () => void }) {
  const first = useLabRun(id, false);
  const done = first.data && first.data.status !== "running" && first.data.status !== "pending";
  const q = useLabRun(id, !!id && !done);
  const r = q.data ?? first.data;
  const sum = r?.summary;
  return (
    <Sheet open={!!id} onOpenChange={(v) => !v && onClose()} title={r?.definition?.title ?? r?.scenario ?? "Lab run"} description={r ? `${r.id} · started ${formatDateTime(r.started_at)}` : undefined}>
      {!r ? (
        q.isError ? <ErrorState error={q.error} /> : <LoadingRows />
      ) : (
        <div className="space-y-6">
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge status={r.status} />
            {r.mode === "live" ? <Badge tone="warning">live provider</Badge> : <ProvenanceBadge value="MOCK_PROVIDER" />}
            {typeof sum?.provenance === "string" ? <span className="text-xs text-muted">{sum.provenance}</span> : null}
          </div>
          {r.error ? <InlineError>{r.error}</InlineError> : null}
          {r.status === "running" || r.status === "pending" ? <p className="text-[13px] text-muted">Running… this panel refreshes every 2 seconds.</p> : null}
          {sum?.protected ? (
            <>
              {sum.spend_prevented_usd != null ? (
                <Card className="p-4">
                  <p className="text-xs text-muted">Spend prevented versus the unprotected replay</p>
                  <p className="text-2xl font-semibold tabular-nums text-fg">
                    {formatUsd(sum.spend_prevented_usd)} {sum.spend_prevented_pct != null ? <span className="text-base text-success">({formatPct(sum.spend_prevented_pct, 1)})</span> : null}
                  </p>
                  <p className="mt-1 text-2xs text-subtle">Mock-provider prices from the gateway's pricing table; no real money moved on a mock run.</p>
                </Card>
              ) : null}
              <div className="grid gap-3 sm:grid-cols-2">
                <Side title="With AgentVault" s={sum.protected} />
                {sum.unprotected ? <Side title="Unprotected replay" s={sum.unprotected} /> : <Card className="p-4 text-[13px] text-muted">This scenario has no unprotected replay.</Card>}
              </div>
            </>
          ) : null}
          {r.definition ? (
            <section>
              <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-subtle">Scenario</h3>
              <p className="text-[13px] text-muted">{r.definition.description}</p>
              <p className="mt-1 text-[13px]">
                <span className="text-subtle">Expected: </span>
                {r.definition.expected}
              </p>
            </section>
          ) : null}
          {r.log?.length ? (
            <section>
              <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-subtle">Request log ({r.log.length})</h3>
              <Table className="max-h-96 overflow-y-auto rounded-md border border-line">
                <thead>
                  <tr>
                    <Th>#</Th>
                    <Th>Side</Th>
                    <Th>Agent / run</Th>
                    <Th>HTTP</Th>
                    <Th>Action</Th>
                    <Th>Code</Th>
                  </tr>
                </thead>
                <tbody>
                  {r.log.map((l, i) => (
                    <tr key={i}>
                      <Td className="text-subtle">{i + 1}</Td>
                      <Td className="text-muted">{l.key ?? "—"}</Td>
                      <Td className="max-w-40 truncate font-mono text-2xs">{[l.agent, l.run].filter(Boolean).join(" / ") || "—"}</Td>
                      <Td>{l.status ?? "—"}</Td>
                      <Td>{l.action ? <ActionBadge action={l.action} /> : l.decision ? <ActionBadge action={l.decision} /> : "—"}</Td>
                      <Td className="font-mono text-2xs text-muted">{l.code ?? ""}</Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            </section>
          ) : null}
        </div>
      )}
    </Sheet>
  );
}

function Side({ title, s }: { title: string; s: LabSideSummary }) {
  return (
    <Card className="p-4">
      <p className="mb-3 text-[13px] font-semibold text-fg">{title}</p>
      <Dl
        className="text-xs"
        items={[
          ["Requests", formatCount(s.requests)],
          ["Reached the provider", formatCount(s.provider_contacted)],
          ["Refused before the provider", formatCount(s.refused_before_provider)],
          ["Spent", formatUsd(s.spent_usd)],
          ["Decisions", Object.entries(s.by_decision ?? {}).map(([k, v]) => `${k} ${v}`).join(" · ") || "—"],
        ]}
      />
    </Card>
  );
}
