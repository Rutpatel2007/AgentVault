import type { ReactNode } from "react";
import { CircleAlert, Inbox, Lock, PlugZap, RefreshCw } from "lucide-react";
import { ApiError } from "@/services/api/client";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/utils/cn";

function Frame({ icon, title, children, action, className }: { icon: ReactNode; title: string; children?: ReactNode; action?: ReactNode; className?: string }) {
  return (
    <div className={cn("flex flex-col items-center justify-center px-6 py-12 text-center", className)} role="status">
      <div className="mb-3 flex size-10 items-center justify-center rounded-lg border border-line bg-card-2 text-muted [&_svg]:size-5">{icon}</div>
      <p className="text-sm font-medium text-fg">{title}</p>
      {children ? <div className="mt-1 max-w-md text-[13px] text-muted">{children}</div> : null}
      {action ? <div className="mt-4">{action}</div> : null}
    </div>
  );
}

export function EmptyState({ title, children, action, icon }: { title: string; children?: ReactNode; action?: ReactNode; icon?: ReactNode }) {
  return <Frame icon={icon ?? <Inbox />} title={title} action={action}>{children}</Frame>;
}

/** A capability the backend does not offer: say so instead of faking it. */
export function NotAvailableState({ title = "Not available in this backend version", children }: { title?: string; children?: ReactNode }) {
  return <Frame icon={<PlugZap />} title={title}>{children}</Frame>;
}

export function PermissionState({ children }: { children?: ReactNode }) {
  return (
    <Frame icon={<Lock />} title="You do not have access to this">
      {children ?? "Your role or project scope does not include it. An admin can change your access in Settings."}
    </Frame>
  );
}

/** Maps an API failure to the right state: unreachable gateway, permission, or a plain error with retry. */
export function ErrorState({ error, onRetry, scopedNotFound = false }: { error: unknown; onRetry?: () => void; scopedNotFound?: boolean }) {
  if (error instanceof ApiError) {
    if (error.isForbidden || (scopedNotFound && error.isNotFound)) {
      return (
        <PermissionState>
          {error.isForbidden
            ? error.message
            : "This view spans every project. Operators limited to specific projects cannot open it in this backend version."}
        </PermissionState>
      );
    }
    if (error.isNetwork) {
      return (
        <Frame icon={<CircleAlert />} title="Cannot reach the gateway" action={onRetry ? <RetryButton onRetry={onRetry} /> : null}>
          {error.message} The data shown may be out of date.
        </Frame>
      );
    }
  }
  const message = error instanceof Error ? error.message : "Something went wrong.";
  return (
    <Frame icon={<CircleAlert />} title="Could not load this" action={onRetry ? <RetryButton onRetry={onRetry} /> : null}>
      {message}
    </Frame>
  );
}

function RetryButton({ onRetry }: { onRetry: () => void }) {
  return (
    <Button size="sm" onClick={onRetry}>
      <RefreshCw /> Try again
    </Button>
  );
}

export function LoadingRows({ rows = 5 }: { rows?: number }) {
  return (
    <div className="space-y-2 p-5" aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} className="h-8 w-full" />
      ))}
    </div>
  );
}

export function InlineError({ children }: { children: ReactNode }) {
  return (
    <p role="alert" className="flex items-start gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-[13px] text-danger">
      <CircleAlert className="mt-0.5 size-4 shrink-0" aria-hidden />
      <span>{children}</span>
    </p>
  );
}
