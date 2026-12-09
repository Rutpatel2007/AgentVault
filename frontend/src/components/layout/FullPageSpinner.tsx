import { LoaderCircle } from "lucide-react";
import { LogoMark } from "./Logo";

export function FullPageSpinner({ label }: { label: string }) {
  return (
    <div className="flex h-full flex-col items-center justify-center gap-4" role="status" aria-live="polite">
      <LogoMark className="size-10" />
      <p className="flex items-center gap-2 text-sm text-muted">
        <LoaderCircle className="size-4 animate-spin" aria-hidden /> {label}
      </p>
    </div>
  );
}
