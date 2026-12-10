import { Sheet } from "@/components/ui/dialog";
import { Dl, JsonBlock } from "@/components/ui/controls";
import { ActionBadge, Mono, ProvenanceBadge, StatusBadge } from "@/components/data/badges";
import { ErrorState, LoadingRows } from "@/components/feedback/states";
import { useRequestDetail } from "@/services/api/queries";
import { formatCount, formatDateTime, formatUsd, microsToUsd, parseApiDate } from "@/utils/format";
import type { TraceEvent } from "@/services/api/types";

const STAGE_LABEL: Record<string, string> = {
  RECEIVED: "Received",
  AUTHENTICATED: "Authenticated",
  POLICY_EVALUATED: "Policy evaluated",
  RESERVATION_CREATED: "Budget reserved",
  PROVIDER_FORWARDED: "Forwarded to provider",
  PROVIDER_RESPONSE: "Provider responded",
  USAGE_EXTRACTED: "Usage extracted",
  SETTLED: "Settled",
  RELEASED: "Reservation released",
  BLOCKED: "Refused",
};

/** One request: decision, reasons, money and the lifecycle trace, from GET /admin/requests/{id}. */
export function RequestDrawer({ id, action, onClose }: { id: string | null; action?: string | null; onClose: () => void }) {
  const q = useRequestDetail(id);
  const d = q.data;
  const r = d?.request;
  const ev = d?.evidence;
  return (
    <Sheet open={!!id} onOpenChange={(v) => !v && onClose()} title={id ? <span className="font-mono">{id}</span> : ""} description="Request evidence: no prompt, completion or credential is stored.">
      {q.isLoading ? <LoadingRows rows={8} /> : null}
      {q.isError ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : null}
      {r && ev ? (
        <div className="space-y-6">
          <div className="flex flex-wrap items-center gap-2">
            <ActionBadge action={action ?? ev.action} />
            <StatusBadge status={r.status} />
            <ProvenanceBadge value={ev.provenance} />
          </div>

          <section>
            <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-subtle">Request</h3>
            <Dl
              items={[
                ["Created", formatDateTime(r.created_at)],
                ["Completed", formatDateTime(r.completed_at)],
                ["Project", <Mono key="p" copy>{r.project_id}</Mono>],
                ["API key", <Mono key="k">{r.api_key_id}</Mono>],
                ["Agent", r.agent_id ?? "—"],
                ["Run", <Mono key="r" copy>{r.run_id}</Mono>],
                ["Parent run", <Mono key="pr">{r.parent_run_id}</Mono>],
                ["Model requested", <span key="m" className="font-mono text-xs">{r.requested_model ?? r.model}</span>],
                ["Model forwarded", <span key="f" className="font-mono text-xs">{ev.provider.forwarded_model ?? "not forwarded"}</span>],
                ["Gateway overhead", r.overhead_ms === null ? "—" : `${r.overhead_ms} ms`],
              ]}
            />
          </section>

          <section>
            <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-subtle">Money</h3>
            <Dl
              items={[
                ["Reserved", formatUsd(microsToUsd(ev.reservation.reserved_micros))],
                ["Actual cost", ev.cost.actual_micros === null ? "—" : <span key="a">{formatUsd(microsToUsd(ev.cost.actual_micros))} <ProvenanceBadge value={ev.cost.provenance} /></span>],
                ["Overage", ev.cost.overage_micros ? formatUsd(microsToUsd(ev.cost.overage_micros)) : "none"],
                ["Tokens in / out", `${formatCount(r.input_tokens)} / ${formatCount(r.output_tokens)}`],
                ["Estimated input", formatCount(r.est_input_tokens)],
                ["Max output tokens", formatCount(r.max_output_tokens)],
                ["Usage source", r.usage_source ?? "—"],
                ["Provider contacted", ev.provider.contacted === null ? "unknown yet" : ev.provider.contacted ? `yes (HTTP ${ev.provider.upstream_status ?? "?"})` : "no"],
              ]}
            />
          </section>

          <section>
            <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-subtle">Why</h3>
            {r.reasons && r.reasons.length ? (
              <ul className="space-y-2">
                {r.reasons.map((x, i) => (
                  <li key={i} className="rounded-md border border-line bg-card-2/60 p-3 text-[13px]">
                    <div className="mb-1 flex flex-wrap items-center gap-2">
                      <ActionBadge action={x.action} />
                      <span className="font-mono text-xs text-muted">{x.code}</span>
                    </div>
                    <p className="text-fg">{x.message}</p>
                    {x.scope ? (
                      <p className="mt-1 text-xs text-muted">
                        Scope: {x.scope.type} {x.scope.key ? <span className="font-mono">{x.scope.key}</span> : null} {x.scope.period ? `(${x.scope.period})` : null}
                      </p>
                    ) : null}
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-[13px] text-muted">No reasons recorded: the request was within every budget and policy.</p>
            )}
            {r.intervention ? <p className="mt-2 text-xs text-muted">Intervention: <span className="font-mono">{r.intervention}</span></p> : null}
          </section>

          <section>
            <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-subtle">Lifecycle</h3>
            <Trace events={d.trace} />
          </section>
        </div>
      ) : null}
    </Sheet>
  );
}

function Trace({ events }: { events: TraceEvent[] }) {
  if (!events.length) return <p className="text-[13px] text-muted">No lifecycle events were recorded for this request.</p>;
  const t0 = parseApiDate(events[0]!.at).getTime();
  return (
    <ol className="relative space-y-3 border-l border-line pl-5">
      {events.map((e) => (
        <li key={e.seq} className="relative">
          <span className="absolute -left-[25px] top-1.5 size-2 rounded-full bg-accent ring-4 ring-card" aria-hidden />
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <span className="text-[13px] font-medium text-fg">{STAGE_LABEL[e.stage] ?? e.stage}</span>
            <span className="font-mono text-2xs text-subtle">+{Math.max(0, parseApiDate(e.at).getTime() - t0)} ms</span>
          </div>
          {e.data && Object.keys(e.data).length ? <JsonBlock value={e.data} className="mt-1.5 max-h-40" /> : null}
        </li>
      ))}
    </ol>
  );
}
