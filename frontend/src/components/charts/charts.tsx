import { useState, type ReactNode } from "react";
import { Area, AreaChart, Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Ban, Check, ChartColumn, Table2, TriangleAlert } from "lucide-react";
import type { SpendPoint } from "@/services/api/types";
import type { Bucket } from "@/services/api/queries";
import { Table, Td, Th } from "@/components/ui/controls";
import { formatCount, formatUsd, formatUsdAxis, parseApiDate } from "@/utils/format";
import { cn } from "@/utils/cn";

// Chart colours come from the design tokens. Outcome colours are status colours (good / warning / critical): each
// series also carries an icon and a label in the legend and tooltip, segments are separated by a 2px surface gap,
// and every chart has a table view, so colour is never the only cue (checked with the dataviz palette validator).
const C = {
  accent: "#7C8CFF",
  allowed: "#24C78A",
  intervened: "#F3B64B",
  refused: "#F05D6C",
  grid: "#252D3A",
  axis: "#929BAA",
  surface: "#121722",
};

export function bucketLabel(t: string, bucket: Bucket): string {
  const d = parseApiDate(t);
  if (bucket === "day") return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  if (bucket === "hour") return d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  return d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
}

function tickLabel(t: string, bucket: Bucket): string {
  const d = parseApiDate(t);
  if (bucket === "day") return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  return d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
}

/** Chart / table toggle wrapper so every chart has an accessible data view. */
export function ChartFrame({ title, description, children, table, actions }: { title: string; description?: ReactNode; children: ReactNode; table: ReactNode; actions?: ReactNode }) {
  const [view, setView] = useState<"chart" | "table">("chart");
  return (
    <section className="rounded-lg border border-line bg-card" aria-label={title}>
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line px-5 py-4">
        <div className="min-w-0 flex-1">
          <h2 className="text-sm font-semibold text-fg">{title}</h2>
          {description ? <p className="mt-1 text-[13px] text-muted">{description}</p> : null}
        </div>
        <div className="flex items-center gap-2">
          {actions}
          <div className="inline-flex rounded-md border border-line bg-canvas p-0.5" role="group" aria-label="View">
            <button type="button" aria-pressed={view === "chart"} onClick={() => setView("chart")} className={cn("flex size-7 items-center justify-center rounded-[5px] text-muted", view === "chart" && "bg-card-2 text-fg")} aria-label="Chart view">
              <ChartColumn className="size-4" />
            </button>
            <button type="button" aria-pressed={view === "table"} onClick={() => setView("table")} className={cn("flex size-7 items-center justify-center rounded-[5px] text-muted", view === "table" && "bg-card-2 text-fg")} aria-label="Table view">
              <Table2 className="size-4" />
            </button>
          </div>
        </div>
      </div>
      {view === "chart" ? <div className="px-3 pb-3 pt-4">{children}</div> : <div className="max-h-80 overflow-y-auto">{table}</div>}
    </section>
  );
}

function TooltipBox({ title, rows }: { title: string; rows: Array<{ label: string; value: string; color?: string; icon?: ReactNode }> }) {
  return (
    <div className="min-w-44 rounded-md border border-line bg-elevated px-3 py-2 text-xs shadow-lg shadow-black/40">
      <p className="mb-1.5 font-medium text-fg">{title}</p>
      {rows.map((r) => (
        <div key={r.label} className="flex items-center justify-between gap-4 py-0.5">
          <span className="flex items-center gap-1.5 text-muted">
            {r.color ? <span className="size-2 rounded-sm" style={{ background: r.color }} aria-hidden /> : null}
            {r.icon}
            {r.label}
          </span>
          <span className="tabular-nums text-fg">{r.value}</span>
        </div>
      ))}
    </div>
  );
}

const axisProps = { stroke: C.axis, tick: { fill: C.axis, fontSize: 11 }, tickLine: false, axisLine: false } as const;

/** Settled spend per bucket. One series, so no legend; the money reserved at admission is in the tooltip and table. */
export function SpendChart({ series, bucket, height = 240 }: { series: SpendPoint[]; bucket: Bucket; height?: number }) {
  return (
    <ChartFrame
      title="Spend over time"
      description="Settled spend per interval, from the request log. Hover for the amount reserved at admission."
      table={
        <Table>
          <thead>
            <tr>
              <Th>Interval</Th>
              <Th align="right">Settled</Th>
              <Th align="right">Reserved at admission</Th>
              <Th align="right">Requests</Th>
            </tr>
          </thead>
          <tbody>
            {series.map((p) => (
              <tr key={p.t}>
                <Td>{bucketLabel(p.t, bucket)}</Td>
                <Td align="right">{formatUsd(p.settled_usd)}</Td>
                <Td align="right">{formatUsd(p.reserved_usd)}</Td>
                <Td align="right">{formatCount(p.requests)}</Td>
              </tr>
            ))}
          </tbody>
        </Table>
      }
    >
      <div style={{ height }}>
        <ResponsiveContainer width="100%" height="100%">
          <AreaChart data={series} margin={{ top: 4, right: 8, left: 0, bottom: 0 }}>
            <defs>
              <linearGradient id="spendFill" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor={C.accent} stopOpacity={0.35} />
                <stop offset="100%" stopColor={C.accent} stopOpacity={0.02} />
              </linearGradient>
            </defs>
            <CartesianGrid stroke={C.grid} strokeDasharray="0" vertical={false} />
            <XAxis dataKey="t" {...axisProps} tickFormatter={(t: string) => tickLabel(t, bucket)} minTickGap={32} />
            <YAxis {...axisProps} width={56} tickFormatter={(v: number) => formatUsdAxis(v)} />
            <Tooltip
              cursor={{ stroke: C.axis, strokeDasharray: "3 3" }}
              content={({ active, payload }) => {
                const p = active && payload?.[0] ? (payload[0].payload as SpendPoint) : null;
                if (!p) return null;
                return (
                  <TooltipBox
                    title={bucketLabel(p.t, bucket)}
                    rows={[
                      { label: "Settled", value: formatUsd(p.settled_usd), color: C.accent },
                      { label: "Reserved at admission", value: formatUsd(p.reserved_usd) },
                      { label: "Requests", value: formatCount(p.requests) },
                    ]}
                  />
                );
              }}
            />
            <Area type="linear" dataKey="settled_usd" name="Settled" stroke={C.accent} strokeWidth={2} fill="url(#spendFill)" isAnimationActive={false} activeDot={{ r: 4, stroke: C.surface, strokeWidth: 2 }} />
          </AreaChart>
        </ResponsiveContainer>
      </div>
    </ChartFrame>
  );
}

export function outcomeCounts(p: Pick<SpendPoint, "actions">) {
  const a = p.actions ?? {};
  return {
    allowed: a.ALLOW ?? 0,
    intervened: (a.WARN ?? 0) + (a.CLAMP ?? 0) + (a.DOWNGRADE ?? 0),
    refused: (a.THROTTLE ?? 0) + (a.HOLD ?? 0) + (a.BLOCK ?? 0),
  };
}

const OUTCOMES = [
  { key: "allowed", label: "Allowed", color: C.allowed, icon: <Check className="size-3" aria-hidden />, meaning: "forwarded unchanged" },
  { key: "intervened", label: "Intervened", color: C.intervened, icon: <TriangleAlert className="size-3" aria-hidden />, meaning: "forwarded with a warning, clamp or downgrade" },
  { key: "refused", label: "Refused", color: C.refused, icon: <Ban className="size-3" aria-hidden />, meaning: "throttled, held or blocked before the provider" },
] as const;

export function OutcomeLegend() {
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-1 px-2 pb-1 text-xs text-muted">
      {OUTCOMES.map((o) => (
        <li key={o.key} className="flex items-center gap-1.5">
          <span className="size-2.5 rounded-sm" style={{ background: o.color }} aria-hidden />
          {o.icon}
          <span className="text-fg">{o.label}</span>
          <span className="hidden sm:inline">— {o.meaning}</span>
        </li>
      ))}
    </ul>
  );
}

/** Requests per bucket, stacked by enforcement outcome. */
export function RequestsChart({ series, bucket, height = 240 }: { series: SpendPoint[]; bucket: Bucket; height?: number }) {
  const data = series.map((p) => ({ t: p.t, ...outcomeCounts(p) }));
  return (
    <ChartFrame
      title="Requests by outcome"
      description="Every request the gateway decided, grouped by what the firewall did."
      table={
        <Table>
          <thead>
            <tr>
              <Th>Interval</Th>
              {OUTCOMES.map((o) => (
                <Th key={o.key} align="right">
                  {o.label}
                </Th>
              ))}
            </tr>
          </thead>
          <tbody>
            {data.map((p) => (
              <tr key={p.t}>
                <Td>{bucketLabel(p.t, bucket)}</Td>
                <Td align="right">{formatCount(p.allowed)}</Td>
                <Td align="right">{formatCount(p.intervened)}</Td>
                <Td align="right">{formatCount(p.refused)}</Td>
              </tr>
            ))}
          </tbody>
        </Table>
      }
    >
      <OutcomeLegend />
      <div style={{ height }}>
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={data} margin={{ top: 8, right: 8, left: 0, bottom: 0 }} barCategoryGap="20%">
            <CartesianGrid stroke={C.grid} vertical={false} />
            <XAxis dataKey="t" {...axisProps} tickFormatter={(t: string) => tickLabel(t, bucket)} minTickGap={32} />
            <YAxis {...axisProps} width={40} allowDecimals={false} />
            <Tooltip
              cursor={{ fill: "rgba(146,155,170,0.08)" }}
              content={({ active, payload }) => {
                const p = active && payload?.[0] ? (payload[0].payload as (typeof data)[number]) : null;
                if (!p) return null;
                return <TooltipBox title={bucketLabel(p.t, bucket)} rows={OUTCOMES.map((o) => ({ label: o.label, value: formatCount(p[o.key]), color: o.color, icon: o.icon }))} />;
              }}
            />
            {OUTCOMES.map((o, i) => (
              <Bar
                key={o.key}
                dataKey={o.key}
                name={o.label}
                stackId="outcome"
                fill={o.color}
                stroke={C.surface}
                strokeWidth={1}
                radius={i === OUTCOMES.length - 1 ? [3, 3, 0, 0] : 0}
                isAnimationActive={false}
                maxBarSize={28}
              />
            ))}
          </BarChart>
        </ResponsiveContainer>
      </div>
    </ChartFrame>
  );
}
