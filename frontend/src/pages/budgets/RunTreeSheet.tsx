import { CircleCheck, CircleX } from "lucide-react";
import { Sheet } from "@/components/ui/dialog";
import { Dl } from "@/components/ui/controls";
import { ErrorState, LoadingRows } from "@/components/feedback/states";
import { useRunTree } from "@/services/api/queries";
import type { RunTree } from "@/services/api/types";
import { formatCount, formatUsd, microsToUsd } from "@/utils/format";

export function RunTreeSheet({ projectId, runId, onClose }: { projectId: string; runId: string | null; onClose: () => void }) {
  const q = useRunTree(projectId, runId);
  return (
    <Sheet open={!!runId} onOpenChange={(v) => !v && onClose()} title={runId ? <span className="font-mono">{runId}</span> : ""} description="The run, its child runs and their spend, from the ledger.">
      {q.isLoading ? <LoadingRows /> : null}
      {q.isError ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : null}
      {q.data ? (
        <div className="space-y-5">
          <div className={`flex items-center gap-2 text-[13px] ${q.data.budget_matches_request_log === false ? "text-danger" : "text-success"}`}>
            {q.data.budget_matches_request_log === false ? <CircleX className="size-4" /> : <CircleCheck className="size-4" />}
            {q.data.budget_matches_request_log === false ? "Run budget does not match the request log" : "Run budget matches the request log"}
          </div>
          <Dl
            items={[
              ["Parent run", q.data.parent_run_id ?? "none"],
              ["Own spend", formatUsd(q.data.own.spent_usd)],
              ["Child runs spend", formatUsd(q.data.children_spent_usd)],
              ["Subtree spend", formatUsd(q.data.subtree_spent_usd)],
              ["Subtree requests", formatCount(q.data.subtree_requests)],
              ["Refused (own)", formatCount(q.data.own.blocked)],
              ["Budget limit", q.data.budget?.limit_micros != null ? formatUsd(microsToUsd(q.data.budget.limit_micros)) : "none"],
              ["Request limit", q.data.budget?.request_limit ? `${q.data.budget.request_count} / ${q.data.budget.request_limit}` : "none"],
              ["Budget status", q.data.budget?.status ?? "—"],
            ]}
          />
          <div>
            <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-subtle">Tree</h3>
            <TreeNode node={q.data} depth={0} />
          </div>
        </div>
      ) : null}
    </Sheet>
  );
}

function TreeNode({ node, depth }: { node: RunTree; depth: number }) {
  return (
    <div style={{ paddingLeft: depth * 16 }}>
      <div className="flex items-center justify-between gap-3 border-b border-line/60 py-1.5 text-[13px]">
        <span className="truncate font-mono text-xs">{depth ? "↳ " : ""}{node.run_id}</span>
        <span className="shrink-0 tabular-nums text-muted">
          {formatUsd(node.subtree_spent_usd)} · {formatCount(node.subtree_requests)} req
        </span>
      </div>
      {node.children.map((c) => (
        <TreeNode key={c.run_id} node={c} depth={depth + 1} />
      ))}
    </div>
  );
}
