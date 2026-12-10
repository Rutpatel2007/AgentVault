import type { ReactNode } from "react";
import { ArrowDownRight, ArrowUpRight, Minus } from "lucide-react";
import { Card } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { Tooltip } from "@/components/ui/tooltip";
import { cn } from "@/utils/cn";

/**
 * One headline number. `delta` compares with the previous period of the same length, computed from the same
 * endpoint; it is omitted when the previous period had nothing (a % change from zero means nothing).
 */
export function KpiCard({
  label,
  value,
  hint,
  delta,
  deltaGoodWhen = "down",
  loading,
  icon,
  footer,
}: {
  label: string;
  value: ReactNode;
  hint?: ReactNode;
  delta?: { current: number; previous: number } | null;
  deltaGoodWhen?: "up" | "down" | "neutral";
  loading?: boolean;
  icon?: ReactNode;
  footer?: ReactNode;
}) {
  return (
    <Card className="flex flex-col gap-2 p-4">
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-medium text-muted">{label}</span>
        {icon ? <span className="text-subtle [&_svg]:size-4">{icon}</span> : null}
      </div>
      {loading ? <Skeleton className="h-7 w-24" /> : <div className="text-2xl font-semibold tracking-tight tabular-nums text-fg">{value}</div>}
      <div className="flex min-h-4 flex-wrap items-center gap-2 text-xs text-muted">
        {delta && !loading ? <Delta {...delta} goodWhen={deltaGoodWhen} /> : null}
        {hint}
      </div>
      {footer}
    </Card>
  );
}

function Delta({ current, previous, goodWhen }: { current: number; previous: number; goodWhen: "up" | "down" | "neutral" }) {
  if (previous === 0) {
    return (
      <Tooltip content="The previous period had none, so there is no percentage to compare.">
        <span className="inline-flex items-center gap-1 text-subtle">
          <Minus className="size-3" /> no prior data
        </span>
      </Tooltip>
    );
  }
  const pct = ((current - previous) / previous) * 100;
  const up = pct > 0;
  const flat = Math.abs(pct) < 0.5;
  const good = goodWhen === "neutral" || flat ? null : (up && goodWhen === "up") || (!up && goodWhen === "down");
  return (
    <span className={cn("inline-flex items-center gap-0.5 font-medium tabular-nums", good === null ? "text-muted" : good ? "text-success" : "text-warning")}>
      {flat ? <Minus className="size-3" /> : up ? <ArrowUpRight className="size-3.5" /> : <ArrowDownRight className="size-3.5" />}
      {flat ? "0%" : `${Math.abs(pct) >= 100 ? Math.round(Math.abs(pct)) : Math.abs(pct).toFixed(1)}%`}
      <span className="ml-1 font-normal text-subtle">vs previous</span>
    </span>
  );
}
