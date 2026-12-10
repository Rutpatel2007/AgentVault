import { useState, type ReactNode } from "react";
import { Ban, Check, Clock3, Copy, Gauge, Hand, Scissors, TrendingDown, TriangleAlert, ShieldCheck, FlaskConical, Calculator } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Tooltip } from "@/components/ui/tooltip";
import type { LadderAction } from "@/services/api/types";
import { cn } from "@/utils/cn";

type Tone = "neutral" | "accent" | "success" | "warning" | "danger";

/** The graduated enforcement ladder, in order. Each stage carries an icon and a label, never colour alone. */
export const LADDER: Array<{ action: LadderAction; label: string; tone: Tone; icon: ReactNode; meaning: string }> = [
  { action: "ALLOW", label: "Allow", tone: "success", icon: <Check />, meaning: "Forwarded within every budget." },
  { action: "WARN", label: "Warn", tone: "warning", icon: <TriangleAlert />, meaning: "Forwarded, with a warning (threshold crossed or a cost the reservation does not cover)." },
  { action: "THROTTLE", label: "Throttle", tone: "warning", icon: <Gauge />, meaning: "Refused for now (429): the key's request rate was exceeded. The client may retry later." },
  { action: "CLAMP", label: "Clamp", tone: "accent", icon: <Scissors />, meaning: "Forwarded with max output tokens reduced to fit the remaining budget." },
  { action: "DOWNGRADE", label: "Downgrade", tone: "accent", icon: <TrendingDown />, meaning: "Forwarded to a cheaper model from the project's downgrade map." },
  { action: "HOLD", label: "Hold", tone: "warning", icon: <Hand />, meaning: "Refused until a person approves a budget extension." },
  { action: "BLOCK", label: "Block", tone: "danger", icon: <Ban />, meaning: "Refused before the provider was contacted." },
];

const BY_ACTION = Object.fromEntries(LADDER.map((l) => [l.action, l])) as Record<LadderAction, (typeof LADDER)[number]>;

export function ActionBadge({ action }: { action: string | null | undefined }) {
  const l = action ? BY_ACTION[action as LadderAction] : undefined;
  if (!l) return <Badge>{action ?? "—"}</Badge>;
  return (
    <Tooltip content={l.meaning}>
      <Badge tone={l.tone} className="cursor-default [&_svg]:size-3">
        {l.icon}
        {l.label}
      </Badge>
    </Tooltip>
  );
}

/** Where a number comes from. A prediction is never shown as a bill. */
const PROVENANCE: Record<string, { label: string; tone: Tone; icon: ReactNode; meaning: string }> = {
  DERIVED: { label: "Derived", tone: "neutral", icon: <Calculator />, meaning: "Computed by the gateway (request log, reservation or estimate, priced with its pricing table)." },
  UNVERIFIED: { label: "Unverified", tone: "warning", icon: <TriangleAlert />, meaning: "The gateway recorded no execution mode for this request." },
  SIMULATED: { label: "Simulated", tone: "accent", icon: <FlaskConical />, meaning: "A Digital Twin prediction. Not a bill and not a measurement." },
  MOCK_PROVIDER: { label: "Mock provider", tone: "neutral", icon: <FlaskConical />, meaning: "Served by the built-in mock provider. No real provider was called and no money was spent." },
  LIVE_PROVIDER: { label: "Live provider", tone: "success", icon: <ShieldCheck />, meaning: "Forwarded to the configured real provider." },
};

export function ProvenanceBadge({ value }: { value: string | null | undefined }) {
  if (!value) return null;
  const p = PROVENANCE[value];
  if (!p) return <Badge>{value}</Badge>;
  return (
    <Tooltip content={p.meaning}>
      <Badge tone={p.tone} className="cursor-default [&_svg]:size-3">
        {p.icon}
        {p.label}
      </Badge>
    </Tooltip>
  );
}

export function StatusBadge({ status }: { status: string | null | undefined }) {
  const s = status ?? "—";
  const tone: Tone =
    s === "completed" || s === "active" || s === "approved" || s === "delivered" || s === "ok"
      ? "success"
      : s === "in_flight" || s === "pending" || s === "running" || s === "held" || s === "sending"
        ? "warning"
        : s === "blocked" || s === "failed" || s === "killed" || s === "rejected" || s === "revoked" || s === "suspended" || s === "error"
          ? "danger"
          : "neutral";
  const icon = tone === "success" ? <Check /> : tone === "warning" ? <Clock3 /> : tone === "danger" ? <Ban /> : null;
  return (
    <Badge tone={tone} className="[&_svg]:size-3">
      {icon}
      {s.replace(/_/g, " ")}
    </Badge>
  );
}

export function CopyButton({ value, label = "Copy", className }: { value: string; label?: string; className?: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      type="button"
      className={cn("inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-xs text-muted hover:bg-card-2 hover:text-fg", className)}
      onClick={() => {
        void navigator.clipboard?.writeText(value).then(() => {
          setDone(true);
          window.setTimeout(() => setDone(false), 1500);
        });
      }}
      aria-label={`${label}: ${value}`}
    >
      {done ? <Check className="size-3.5 text-success" /> : <Copy className="size-3.5" />}
      {done ? "Copied" : null}
    </button>
  );
}

/** A short id in monospace with a copy affordance. */
export function Mono({ children, copy, className }: { children: string | null | undefined; copy?: boolean; className?: string }) {
  if (!children) return <span className="text-subtle">—</span>;
  return (
    <span className={cn("inline-flex max-w-full items-center gap-1", className)}>
      <span className="truncate font-mono text-xs text-fg" title={children}>
        {children}
      </span>
      {copy ? <CopyButton value={children} /> : null}
    </span>
  );
}
