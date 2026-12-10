import { useState, type ReactNode } from "react";
import { Modal } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/input";
import { InlineError } from "@/components/feedback/states";

/**
 * Confirmation for destructive or money-moving actions. The action runs only on the explicit confirm button;
 * the server still decides (this is not authorization). With `typeToConfirm`, the operator must type that text.
 */
export function ConfirmDialog({
  open,
  onOpenChange,
  title,
  children,
  confirmLabel,
  tone = "danger",
  onConfirm,
  pending,
  error,
  typeToConfirm,
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  title: string;
  children: ReactNode;
  confirmLabel: string;
  tone?: "danger" | "primary";
  onConfirm: () => void;
  pending?: boolean;
  error?: string | null;
  typeToConfirm?: string;
}) {
  const [typed, setTyped] = useState("");
  const blocked = typeToConfirm !== undefined && typed.trim() !== typeToConfirm;
  return (
    <Modal
      open={open}
      onOpenChange={(v) => {
        if (!v) setTyped("");
        onOpenChange(v);
      }}
      title={title}
      footer={
        <>
          <Button variant="ghost" onClick={() => onOpenChange(false)} disabled={pending}>
            Cancel
          </Button>
          <Button variant={tone === "danger" ? "danger" : "primary"} onClick={onConfirm} loading={pending} disabled={blocked}>
            {confirmLabel}
          </Button>
        </>
      }
    >
      <div className="space-y-4 text-[13px] text-muted">
        {children}
        {typeToConfirm !== undefined ? (
          <div>
            <Label htmlFor="confirm-type">
              Type <span className="font-mono text-fg">{typeToConfirm}</span> to confirm
            </Label>
            <Input id="confirm-type" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
          </div>
        ) : null}
        {error ? <InlineError>{error}</InlineError> : null}
      </div>
    </Modal>
  );
}
