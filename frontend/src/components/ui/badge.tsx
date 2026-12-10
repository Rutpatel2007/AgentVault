import type { HTMLAttributes } from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/utils/cn";

const badgeVariants = cva("inline-flex items-center gap-1.5 rounded-sm border px-1.5 py-0.5 text-2xs font-medium uppercase tracking-wide", {
  variants: {
    tone: {
      neutral: "border-line bg-card-2 text-muted",
      accent: "border-accent/30 bg-accent/10 text-accent",
      success: "border-success/30 bg-success/10 text-success",
      warning: "border-warning/30 bg-warning/10 text-warning",
      danger: "border-danger/30 bg-danger/10 text-danger",
    },
  },
  defaultVariants: { tone: "neutral" },
});

export interface BadgeProps extends HTMLAttributes<HTMLSpanElement>, VariantProps<typeof badgeVariants> {}

export function Badge({ className, tone, ...props }: BadgeProps) {
  return <span className={cn(badgeVariants({ tone }), className)} {...props} />;
}

export function StatusDot({ tone = "neutral", pulse = false, className }: { tone?: "neutral" | "success" | "warning" | "danger" | "accent"; pulse?: boolean; className?: string }) {
  const color = { neutral: "bg-subtle", success: "bg-success", warning: "bg-warning", danger: "bg-danger", accent: "bg-accent" }[tone];
  return (
    <span className={cn("relative inline-flex size-2", className)} aria-hidden>
      {pulse ? <span className={cn("absolute inline-flex size-full animate-ping rounded-full opacity-50", color)} /> : null}
      <span className={cn("relative inline-flex size-2 rounded-full", color)} />
    </span>
  );
}
