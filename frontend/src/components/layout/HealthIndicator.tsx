import { useGatewayReady } from "@/hooks/useGatewayHealth";
import { StatusDot } from "@/components/ui/badge";
import { Tooltip } from "@/components/ui/tooltip";
import { formatRelative } from "@/utils/format";

// Shown only from evidence: GET /health/ready checks the database, the schema version and the reconciler loop.
// "Ready" appears only when the gateway itself says ready; no answer is shown as unreachable, never as healthy.
export function HealthIndicator() {
  const q = useGatewayReady();
  let tone: "success" | "warning" | "danger" | "neutral" = "neutral";
  let label = "Checking gateway";
  if (q.data) {
    tone = q.data.status === "ready" ? "success" : "danger";
    label = q.data.status === "ready" ? "Gateway ready" : "Gateway not ready";
  } else if (q.isError) {
    tone = "danger";
    label = "Gateway unreachable";
  }
  const stale = q.data && q.isError;
  if (stale) tone = "warning";

  const detail = (
    <div className="space-y-1">
      <p className="font-medium">{label}{stale ? " (last check failed)" : ""}</p>
      {q.data ? (
        <ul className="space-y-0.5 text-muted">
          {Object.entries(q.data.checks).map(([k, v]) => (
            <li key={k}>
              <span className="text-fg">{k}</span>: {v}
            </li>
          ))}
        </ul>
      ) : null}
      <p className="text-subtle">From GET /health/ready · {q.dataUpdatedAt ? `checked ${formatRelative(new Date(q.dataUpdatedAt))}` : "not checked yet"}</p>
    </div>
  );
  return (
    <Tooltip content={detail}>
      <button type="button" className="flex h-8 items-center gap-2 rounded-md border border-line bg-card px-2.5 text-xs text-muted hover:text-fg" aria-label={label}>
        <StatusDot tone={tone} />
        <span className="hidden md:inline">{label}</span>
      </button>
    </Tooltip>
  );
}

export function EnvironmentBadge() {
  const q = useGatewayReady();
  if (!q.data) return null;
  const env = q.data.environment;
  const prod = env === "production";
  return (
    <Tooltip content={`Gateway environment (DOW_ENV) · execution mode: ${q.data.execution_mode}`}>
      <span
        className={
          "hidden h-6 items-center rounded-sm border px-2 text-2xs font-semibold uppercase tracking-wider sm:inline-flex " +
          (prod ? "border-danger/40 bg-danger/10 text-danger" : "border-line bg-card-2 text-muted")
        }
      >
        {env}
      </span>
    </Tooltip>
  );
}
