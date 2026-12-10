import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { CircleCheck, CircleX, FlaskConical, Info, Star } from "lucide-react";
import { PageBody, PageHeader } from "@/components/layout/PageHeader";
import { ProjectSelect } from "@/components/layout/ProjectSelect";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Sheet } from "@/components/ui/dialog";
import { FieldHint, Input, Label } from "@/components/ui/input";
import { Dl, JsonBlock, Select, Table, Td, Th, Textarea } from "@/components/ui/controls";
import { ProvenanceBadge, StatusBadge } from "@/components/data/badges";
import { EmptyState, ErrorState, InlineError, LoadingRows, PermissionState } from "@/components/feedback/states";
import { useSingleProject } from "@/hooks/useScope";
import { useAccuracy, useTwinComparison } from "@/services/api/queries";
import { useAuth } from "@/services/auth/AuthContext";
import { can } from "@/services/auth/roles";
import { api } from "@/services/api/client";
import type { PlanView, TwinPreview } from "@/services/api/types";
import { formatCount, formatDateTime, formatPct, formatUsd } from "@/utils/format";
import { cn } from "@/utils/cn";

export function DigitalTwinPage() {
  const { project, projects, setProject, loading } = useSingleProject();
  return (
    <>
      <PageHeader
        title="Digital Twin"
        description="Estimate what a task will cost in LLM calls before it runs, and compare past predictions with what runs actually spent."
        actions={<ProjectSelect projects={projects} value={project?.id} onChange={setProject} />}
      />
      <PageBody>
        <p className="flex items-start gap-2 rounded-md border border-accent/25 bg-accent/5 px-4 py-3 text-[13px] text-muted">
          <Info className="mt-0.5 size-4 shrink-0 text-accent" aria-hidden />
          <span>
            Every figure on this page marked <ProvenanceBadge value="SIMULATED" /> is a model's prediction, not a bill. It covers LLM calls through the gateway only; tool and infrastructure costs are not observed. Actual
            spend comes from the request log.
          </span>
        </p>
        {loading ? <LoadingRows /> : !project ? <EmptyState title="No project selected" /> : <TwinBody key={project.id} projectId={project.id} />}
      </PageBody>
    </>
  );
}

function TwinBody({ projectId }: { projectId: string }) {
  return (
    <>
      <Preview projectId={projectId} />
      <Accuracy projectId={projectId} />
    </>
  );
}

function Preview({ projectId }: { projectId: string }) {
  const { me } = useAuth();
  const [description, setDescription] = useState("");
  const [complexity, setComplexity] = useState("");
  const [context, setContext] = useState("");
  const [margin, setMargin] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const m = useMutation({ mutationFn: (body: Record<string, unknown>) => api.post<TwinPreview>(`/admin/projects/${encodeURIComponent(projectId)}/twin/preview`, body) });
  if (!can(me?.role, "operator"))
    return (
      <Card>
        <PermissionState>Running a preview needs the operator role. Past predictions and their accuracy are below.</PermissionState>
      </Card>
    );
  const submit = () => {
    setErr(null);
    if (!description.trim()) return setErr("Describe the task.");
    const task: Record<string, unknown> = { description: description.trim() };
    if (complexity) task.complexity_level = complexity;
    if (context.trim()) {
      const n = Number(context);
      if (!Number.isInteger(n) || n < 0) return setErr("Context length is a whole number of tokens.");
      task.context_length = n;
    }
    const body: Record<string, unknown> = { task };
    if (margin.trim()) {
      const v = Number(margin);
      if (!(v >= 1 && v <= 5)) return setErr("The margin is between 1 and 5.");
      body.margin = v;
    }
    m.mutate(body);
  };
  const r = m.data;
  return (
    <div className="grid gap-4 xl:grid-cols-[minmax(20rem,26rem)_1fr]">
      <Card>
        <CardHeader>
          <div>
            <CardTitle>Preview a task</CardTitle>
            <CardDescription>Runs the same prediction and plan selection as registering a run, without registering it, reserving money or creating a budget.</CardDescription>
          </div>
        </CardHeader>
        <CardContent>
          <form
            className="space-y-4"
            onSubmit={(e) => {
              e.preventDefault();
              submit();
            }}
          >
            <div>
              <Label htmlFor="tw-desc">Task</Label>
              <Textarea id="tw-desc" value={description} onChange={(e) => setDescription(e.target.value)} rows={4} placeholder="e.g. Research the top 5 vendors for SOC 2 automation and write a comparison" maxLength={20000} />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <Label htmlFor="tw-cx">Complexity</Label>
                <Select id="tw-cx" value={complexity} onChange={(e) => setComplexity(e.target.value)} className="w-full">
                  <option value="">Infer from the task</option>
                  <option value="simple">Simple</option>
                  <option value="medium">Medium</option>
                  <option value="complex">Complex</option>
                </Select>
              </div>
              <div>
                <Label htmlFor="tw-ctx">Context (tokens)</Label>
                <Input id="tw-ctx" inputMode="numeric" value={context} onChange={(e) => setContext(e.target.value)} placeholder="Default" />
              </div>
            </div>
            <div>
              <Label htmlFor="tw-margin">Safety margin</Label>
              <Input id="tw-margin" inputMode="decimal" value={margin} onChange={(e) => setMargin(e.target.value)} placeholder="Project calibration or 1.5" />
              <FieldHint>The run budget would be the plan's upper bound × this margin (1 to 5).</FieldHint>
            </div>
            {err ? <InlineError>{err}</InlineError> : null}
            {m.error ? <InlineError>{m.error.message}</InlineError> : null}
            <Button type="submit" variant="primary" loading={m.isPending} className="w-full">
              <FlaskConical /> Predict cost
            </Button>
          </form>
        </CardContent>
      </Card>
      <div className="space-y-4">
        {!r ? (
          <Card className="flex min-h-64 items-center justify-center">
            <EmptyState title="No preview yet" icon={<FlaskConical />}>
              The twin compares three plans (cost, balanced, quality) and picks the one the project's policy admits.
            </EmptyState>
          </Card>
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-2 text-[13px]">
              <ProvenanceBadge value={r.provenance} />
              <Badge>Not stored</Badge>
              {r.held ? (
                <Badge tone="warning">Would be held: no admissible plan</Badge>
              ) : r.plans.some((p) => p.selected && p.twin_policy?.admissible === false) ? (
                <Badge tone="warning">No plan meets the twin policy · advisory pick: {r.selected_plan}</Badge>
              ) : (
                <Badge tone="success">Selected: {r.selected_plan}</Badge>
              )}
              <span className="text-muted">margin ×{r.margin}</span>
            </div>
            <div className="grid gap-3 lg:grid-cols-3">
              {r.plans.map((p) => (
                <PlanCard key={p.plan_name} plan={p} />
              ))}
            </div>
            <Card>
              <CardContent className="space-y-3">
                {r.explanation ? <p className="text-[13px] text-fg">{r.explanation}</p> : null}
                <Dl
                  items={[
                    ["Run budget it would enforce", r.enforced_run_limit_usd === null ? "none" : formatUsd(r.enforced_run_limit_usd)],
                    ["Run request limit", r.enforced_run_request_limit === null ? "none" : formatCount(r.enforced_run_request_limit)],
                    ["Project money remaining", r.project_remaining_usd === null ? "no project limit" : formatUsd(r.project_remaining_usd)],
                    ["Twin policy enforced", r.twin_policy_enforced ? "yes (runs with no admissible plan are held)" : "no (advisory: cheapest admissible plan)"],
                  ]}
                />
                <p className="text-xs text-subtle">{r.note}</p>
              </CardContent>
            </Card>
          </>
        )}
      </div>
    </div>
  );
}

function PlanCard({ plan: p }: { plan: PlanView }) {
  const ok = (p.twin_policy?.admissible ?? true) && (p.gateway_policy?.fits ?? true);
  return (
    <Card className={cn("flex flex-col", p.selected && "border-accent/60 ring-1 ring-accent/30")}>
      <div className="border-b border-line px-4 py-3">
        <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
          <p className="min-w-0 text-[13px] font-semibold text-fg">{p.plan_name}</p>
          {p.selected ? (
            <Badge tone="accent" className="shrink-0 [&_svg]:size-3">
              <Star /> {p.twin_policy?.admissible === false ? "Selected (advisory)" : "Selected"}
            </Badge>
          ) : null}
        </div>
        <p className="truncate font-mono text-2xs text-muted">{p.model}</p>
      </div>
      <div className="space-y-3 px-4 py-3">
        <div>
          <p className="text-2xs uppercase tracking-wide text-subtle">Predicted LLM cost</p>
          <p className="text-xl font-semibold tabular-nums text-fg">{formatUsd(p.predicted_usd)}</p>
          <p className="text-xs tabular-nums text-muted">
            range {formatUsd(p.lower_usd)} – {formatUsd(p.upper_usd)}
          </p>
        </div>
        <Dl
          className="grid-cols-[auto_1fr] text-xs"
          items={[
            ["LLM calls", formatCount(p.assumptions.llm_calls)],
            ["Tokens in / out", `${formatCount(p.assumptions.input_tokens)} / ${formatCount(p.assumptions.output_tokens)}`],
            ["Retries", formatCount(p.assumptions.retries)],
            ["Quality", p.quality_score === null ? "—" : p.quality_score.toFixed(2)],
            ["Risk", p.risk_score === null ? "—" : p.risk_score.toFixed(2)],
          ]}
        />
        <div className={cn("flex items-start gap-1.5 text-xs", ok ? "text-success" : "text-warning")}>
          {ok ? <CircleCheck className="mt-0.5 size-3.5 shrink-0" /> : <CircleX className="mt-0.5 size-3.5 shrink-0" />}
          <span>{ok ? "Admissible and fits the gateway's budgets" : [...(p.twin_policy?.rejections ?? []), ...(p.gateway_policy?.problems ?? [])].join("; ") || "Not admissible"}</span>
        </div>
      </div>
    </Card>
  );
}

function Accuracy({ projectId }: { projectId: string }) {
  const q = useAccuracy(projectId);
  const [run, setRun] = useState<string | null>(null);
  const a = q.data;
  return (
    <Card>
      <CardHeader>
        <div>
          <CardTitle>Prediction accuracy</CardTitle>
          <CardDescription>Registered runs (POST /v1/dow/runs): what the twin predicted before the run, against what the run spent.</CardDescription>
        </div>
      </CardHeader>
      {q.isError ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : !a ? (
        <LoadingRows />
      ) : (
        <>
          <CardContent className="space-y-3">
            {!a.sufficient_data ? (
              <p className="flex items-start gap-2 rounded-md border border-warning/30 bg-warning/10 px-3 py-2 text-[13px] text-warning">
                <Info className="mt-0.5 size-4 shrink-0" aria-hidden /> {a.note ?? "Not enough completed runs to measure accuracy."}
              </p>
            ) : null}
            <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
              <Stat label="Completed runs" value={formatCount(a.completed_runs)} />
              <Stat label="Mean abs. % error" value={formatPct(a.mape_pct, 1)} />
              <Stat label="Under-estimated" value={a.underestimation_rate === null ? "—" : formatPct(a.underestimation_rate * 100)} />
              <Stat label="Actual inside range" value={a.range_coverage === null ? "—" : formatPct(a.range_coverage * 100)} />
              <Stat label="Suggested margin (p90)" value={a.suggested_margin_p90 === null ? "—" : `×${a.suggested_margin_p90}`} />
            </div>
          </CardContent>
          {a.runs.length === 0 ? (
            <EmptyState title="No registered runs">Register runs with POST /v1/dow/runs to compare predictions with actual spend.</EmptyState>
          ) : (
            <Table>
              <thead>
                <tr>
                  <Th>Run</Th>
                  <Th>Plan</Th>
                  <Th>Status</Th>
                  <Th align="right">Predicted</Th>
                  <Th align="right">Actual</Th>
                  <Th align="right">Error</Th>
                </tr>
              </thead>
              <tbody>
                {a.runs.map((r) => (
                  <tr key={r.run_id} className="cursor-pointer hover:bg-card-2/40" onClick={() => setRun(r.run_id)}>
                    <Td>
                      <button type="button" className="max-w-56 truncate font-mono text-xs hover:text-accent" onClick={() => setRun(r.run_id)}>
                        {r.run_id}
                      </button>
                    </Td>
                    <Td className="text-muted">{r.plan ?? "—"}</Td>
                    <Td>
                      <StatusBadge status={r.status} />
                    </Td>
                    <Td align="right">{formatUsd(r.predicted_usd)}</Td>
                    <Td align="right">{formatUsd(r.actual_usd)}</Td>
                    <Td align="right" className="text-muted">
                      {r.predicted_usd && r.actual_usd !== null ? formatPct(((r.actual_usd - r.predicted_usd) / r.predicted_usd) * 100) : "—"}
                    </Td>
                  </tr>
                ))}
              </tbody>
            </Table>
          )}
        </>
      )}
      <ComparisonSheet projectId={projectId} runId={run} onClose={() => setRun(null)} />
    </Card>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-md border border-line bg-card-2/50 px-3 py-2">
      <p className="text-2xs text-muted">{label}</p>
      <p className="text-base font-semibold tabular-nums text-fg">{value}</p>
    </div>
  );
}

function ComparisonSheet({ projectId, runId, onClose }: { projectId: string; runId: string | null; onClose: () => void }) {
  const q = useTwinComparison(projectId, runId);
  const d = q.data;
  const before = d?.before as (Record<string, unknown> & { predicted_usd?: number; lower_usd?: number; upper_usd?: number; selected_plan?: string; model?: string }) | null | undefined;
  const during = d?.during as (Record<string, unknown> & { spent_usd?: number; requests?: number; llm_calls?: number; refused?: number }) | null | undefined;
  const after = d?.after as (Record<string, unknown> & { actual_usd?: number; error_pct?: number }) | null | undefined;
  return (
    <Sheet open={!!runId} onOpenChange={(v) => !v && onClose()} title={runId ? <span className="font-mono">{runId}</span> : ""} description="Before (prediction), during (request log) and after (completed run).">
      {q.isLoading ? <LoadingRows /> : null}
      {q.isError ? <ErrorState error={q.error} /> : null}
      {d ? (
        <div className="space-y-6">
          <div className="flex flex-wrap gap-2">
            <StatusBadge status={d.status} />
            {d.resolution ? <Badge tone="accent">resolved: {d.resolution}</Badge> : null}
          </div>
          <section>
            <h3 className="mb-2 flex items-center gap-2 text-xs font-medium uppercase tracking-wide text-subtle">
              Before <ProvenanceBadge value="SIMULATED" />
            </h3>
            {before ? (
              <Dl
                items={[
                  ["Stored at", formatDateTime(before.stored_at as string)],
                  ["Plan", String(before.selected_plan ?? "—")],
                  ["Model", String(before.model || "—")],
                  ["Predicted", formatUsd(before.predicted_usd)],
                  ["Range", `${formatUsd(before.lower_usd)} – ${formatUsd(before.upper_usd)}`],
                ]}
              />
            ) : (
              <p className="text-[13px] text-muted">No prediction stored.</p>
            )}
          </section>
          <section>
            <h3 className="mb-2 flex items-center gap-2 text-xs font-medium uppercase tracking-wide text-subtle">
              During <ProvenanceBadge value="DERIVED" />
            </h3>
            {during ? (
              <Dl
                items={[
                  ["Spent so far", formatUsd(during.spent_usd)],
                  ["Requests", formatCount(during.requests)],
                  ["LLM calls", formatCount(during.llm_calls)],
                  ["Refused", formatCount(during.refused)],
                ]}
              />
            ) : null}
          </section>
          <section>
            <h3 className="mb-2 flex items-center gap-2 text-xs font-medium uppercase tracking-wide text-subtle">
              After <ProvenanceBadge value="DERIVED" />
            </h3>
            {after ? <JsonBlock value={after} /> : <p className="text-[13px] text-muted">The run has not completed, so there is no final comparison yet.</p>}
          </section>
          {d.resolved_by ? <p className="text-xs text-muted">Resolved by {d.resolved_by} at {formatDateTime(d.resolved_at)}</p> : null}
        </div>
      ) : null}
    </Sheet>
  );
}
