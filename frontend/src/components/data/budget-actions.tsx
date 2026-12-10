import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Pencil, Power, PowerOff } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/dialog";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { FieldHint, Input, Label } from "@/components/ui/input";
import { Checkbox } from "@/components/ui/controls";
import { InlineError } from "@/components/feedback/states";
import { api } from "@/services/api/client";
import { useAuth } from "@/services/auth/AuthContext";
import { can } from "@/services/auth/roles";
import type { Budget } from "@/services/api/types";
import { formatUsd } from "@/utils/format";

// Budget changes go through PUT /admin/projects/{id}/budgets. The server enforces roles: operators may kill or
// reactivate a scope; only admins change limits. The UI hides what the role cannot do, but never relies on it.

export function scopeLabel(b: Pick<Budget, "scope_type" | "scope_key" | "period">): string {
  const who = b.scope_type === "project" ? "Project" : `${b.scope_type[0]!.toUpperCase()}${b.scope_type.slice(1)} ${b.scope_key}`;
  return b.period === "total" ? who : `${who} (${b.period})`;
}

export function useBudgetMutation(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Record<string, unknown>) => api.put<Budget>(`/admin/projects/${encodeURIComponent(projectId)}/budgets`, body),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["usage"] });
      void qc.invalidateQueries({ queryKey: ["run-tree"] });
    },
  });
}

/** Kill switch: stops a scope at once (every new request in it is refused) or brings it back. */
export function KillSwitchButton({ projectId, budget, size = "sm" }: { projectId: string; budget: Budget; size?: "sm" | "icon-sm" }) {
  const { me } = useAuth();
  const [open, setOpen] = useState(false);
  const m = useBudgetMutation(projectId);
  if (!can(me?.role, "operator")) return null;
  const killed = budget.status === "killed";
  const label = scopeLabel(budget);
  return (
    <>
      <Button size={size} variant={killed ? "secondary" : size === "sm" ? "danger" : "ghost"} className={!killed && size !== "sm" ? "text-danger/80 hover:bg-danger/10 hover:text-danger" : undefined} onClick={() => setOpen(true)} aria-label={killed ? `Reactivate ${label}` : `Kill ${label}`}>
        {killed ? <Power /> : <PowerOff />}
        {size === "sm" ? (killed ? "Reactivate" : "Kill") : null}
      </Button>
      <ConfirmDialog
        open={open}
        onOpenChange={(v) => {
          setOpen(v);
          if (!v) m.reset();
        }}
        title={killed ? `Reactivate ${label}?` : `Kill ${label}?`}
        confirmLabel={killed ? "Reactivate" : "Kill now"}
        tone={killed ? "primary" : "danger"}
        pending={m.isPending}
        error={m.error?.message}
        onConfirm={() =>
          m.mutate(
            { scope_type: budget.scope_type, scope_key: budget.scope_key, period: budget.period, status: killed ? "active" : "killed" },
            { onSuccess: () => setOpen(false) },
          )
        }
      >
        {killed ? (
          <p>Requests in this scope will be checked against its budget again. The change is recorded in the audit log.</p>
        ) : (
          <p>
            Every new request in this scope will be refused before it reaches the provider, until someone reactivates it. Requests already in flight finish. The change is recorded in the audit log.
          </p>
        )}
      </ConfirmDialog>
    </>
  );
}

/** Edit a budget's limits (admin). */
export function EditLimitButton({ projectId, budget }: { projectId: string; budget: Budget }) {
  const { me } = useAuth();
  const [open, setOpen] = useState(false);
  if (!can(me?.role, "admin")) return null;
  return (
    <>
      <Button size="icon-sm" variant="ghost" onClick={() => setOpen(true)} aria-label={`Edit limit of ${scopeLabel(budget)}`}>
        <Pencil />
      </Button>
      {open ? <EditLimitDialog projectId={projectId} budget={budget} onClose={() => setOpen(false)} /> : null}
    </>
  );
}

export function EditLimitDialog({ projectId, budget, onClose, isNew }: { projectId: string; budget: Pick<Budget, "scope_type" | "scope_key" | "period" | "limit_usd" | "request_limit" | "spent_usd">; onClose: () => void; isNew?: boolean }) {
  const m = useBudgetMutation(projectId);
  const [limit, setLimit] = useState(budget.limit_usd === null ? "" : String(budget.limit_usd));
  const [reqLimit, setReqLimit] = useState(budget.request_limit === null ? "" : String(budget.request_limit));
  const [clear, setClear] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const submit = () => {
    setErr(null);
    const body: Record<string, unknown> = { scope_type: budget.scope_type, scope_key: budget.scope_key, period: budget.period };
    if (clear) body.clear_limit = true;
    else if (limit.trim() !== "") {
      const v = Number(limit);
      if (!Number.isFinite(v) || v < 0) return setErr("The limit must be a positive amount in USD.");
      body.limit_usd = v;
    }
    if (reqLimit.trim() !== "") {
      const n = Number(reqLimit);
      if (!Number.isInteger(n) || n <= 0) return setErr("The request limit must be a whole number above zero.");
      body.request_limit = n;
    }
    m.mutate(body, { onSuccess: onClose });
  };

  return (
    <Modal
      open
      onOpenChange={(v) => !v && onClose()}
      title={isNew ? "Set a budget" : `Edit ${scopeLabel(budget)}`}
      description={`Spent so far: ${formatUsd(budget.spent_usd)}. A new limit applies to the next request.`}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" onClick={submit} loading={m.isPending}>
            Save
          </Button>
        </>
      }
    >
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <div>
          <Label htmlFor="limit-usd">Limit (USD)</Label>
          <Input id="limit-usd" inputMode="decimal" value={limit} onChange={(e) => setLimit(e.target.value)} disabled={clear} placeholder="No limit" />
          <FieldHint>Spent plus reserved money may not exceed this. Leave empty to keep the current limit.</FieldHint>
        </div>
        <div>
          <Label htmlFor="limit-req">Request limit</Label>
          <Input id="limit-req" inputMode="numeric" value={reqLimit} onChange={(e) => setReqLimit(e.target.value)} placeholder="No request limit" />
        </div>
        {!isNew && budget.limit_usd !== null ? <Checkbox id="limit-clear" checked={clear} onChange={setClear} label="Remove the money limit" hint="The scope is then limited only by its parents." /> : null}
        {err ? <InlineError>{err}</InlineError> : null}
        {m.error ? <InlineError>{m.error.message}</InlineError> : null}
        <button type="submit" className="hidden" />
      </form>
    </Modal>
  );
}
