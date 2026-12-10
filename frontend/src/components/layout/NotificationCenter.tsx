import { Link } from "react-router";
import { Bell, Hourglass, ShieldAlert } from "lucide-react";
import { usePendingApprovals, useHeldRuns } from "@/hooks/useAttention";
import { useAuth } from "@/services/auth/AuthContext";
import { ApiError } from "@/services/api/client";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { formatRelative, formatUsd } from "@/utils/format";

// What is waiting for a person right now: pending budget approvals and runs the Digital Twin held.
// Both come from the gateway (GET /admin/approvals, GET /admin/held-runs); nothing here is generated.
export function NotificationCenter() {
  const { me } = useAuth();
  const scoped = me?.project_ids != null;
  const approvals = usePendingApprovals(!scoped);
  const held = useHeldRuns(!scoped);
  const count = (approvals.data?.length ?? 0) + (held.data?.length ?? 0);
  const failed = approvals.error instanceof ApiError || held.error instanceof ApiError;

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          className="relative flex size-8 items-center justify-center rounded-md border border-line bg-card text-muted hover:text-fg"
          aria-label={count ? `${count} items need attention` : "Notifications"}
        >
          <Bell className="size-4" aria-hidden />
          {count > 0 ? (
            <span className="absolute -right-1 -top-1 flex h-4 min-w-4 items-center justify-center rounded-full bg-warning px-1 text-[10px] font-semibold text-canvas tabular">
              {count > 99 ? "99+" : count}
            </span>
          ) : null}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent className="w-80">
        <DropdownMenuLabel>Needs attention</DropdownMenuLabel>
        {scoped ? (
          <p className="px-2.5 py-2 text-xs text-muted">Cross-project queues are not available to operators limited to specific projects in this backend version.</p>
        ) : failed ? (
          <p className="px-2.5 py-2 text-xs text-danger">Could not load approvals or held runs.</p>
        ) : approvals.isLoading || held.isLoading ? (
          <p className="px-2.5 py-2 text-xs text-muted">Loading…</p>
        ) : count === 0 ? (
          <p className="px-2.5 py-2 text-xs text-muted">Nothing is waiting for approval.</p>
        ) : (
          <>
            {(approvals.data ?? []).slice(0, 5).map((a) => (
              <DropdownMenuItem key={a.id} asChild>
                <Link to="/alerts">
                  <ShieldAlert className="!text-warning" />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate">Budget approval: {a.scope_type} {a.scope_key || ""}</span>
                    <span className="block text-2xs text-muted">
                      {formatUsd(a.spent_usd)} of {formatUsd(a.limit_usd)} · {formatRelative(a.created_at)}
                    </span>
                  </span>
                </Link>
              </DropdownMenuItem>
            ))}
            {(held.data ?? []).slice(0, 5).map((h) => (
              <DropdownMenuItem key={`${h.project_id}/${h.run_id}`} asChild>
                <Link to="/alerts">
                  <Hourglass className="!text-warning" />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate">Run held: {h.run_id}</span>
                    <span className="block text-2xs text-muted">No admissible plan · {formatRelative(h.created_at)}</span>
                  </span>
                </Link>
              </DropdownMenuItem>
            ))}
          </>
        )}
        <DropdownMenuSeparator />
        <DropdownMenuItem asChild>
          <Link to="/alerts">Open Alerts</Link>
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
