import { useState, type FormEvent } from "react";
import { Check, Copy } from "lucide-react";
import { api, ApiError } from "@/services/api/client";
import type { MfaSetupResponse } from "@/services/api/types";
import { Button } from "@/components/ui/button";
import { FieldHint, Input, Label } from "@/components/ui/input";
import { InlineError } from "@/components/feedback/states";

function CopyField({ label, value }: { label: string; value: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div>
      <p className="mb-1.5 text-[13px] font-medium">{label}</p>
      <div className="flex items-start gap-2">
        <code className="min-w-0 flex-1 break-all rounded-md border border-line bg-canvas px-3 py-2 font-mono text-xs text-fg">{value}</code>
        <Button
          type="button"
          size="icon-sm"
          aria-label={`Copy ${label}`}
          onClick={async () => {
            try {
              await navigator.clipboard.writeText(value);
              setCopied(true);
              window.setTimeout(() => setCopied(false), 1500);
            } catch {
              /* clipboard blocked: the value is visible to select by hand */
            }
          }}
        >
          {copied ? <Check /> : <Copy />}
        </Button>
      </div>
    </div>
  );
}

/** TOTP enrolment: POST /admin/mfa/setup (secret shown once), then POST /admin/mfa/enable with a current code. */
export function MfaEnrolment({ onEnabled }: { onEnabled: () => void | Promise<void> }) {
  const [setup, setSetup] = useState<MfaSetupResponse | null>(null);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function start() {
    setBusy(true);
    setError(null);
    try {
      setSetup(await api.post<MfaSetupResponse>("/admin/mfa/setup"));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not start setup.");
    } finally {
      setBusy(false);
    }
  }

  async function confirm(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.post("/admin/mfa/enable", { code: code.trim() });
      setSetup(null);
      setCode("");
      await onEnabled();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not confirm the code.");
    } finally {
      setBusy(false);
    }
  }

  if (!setup) {
    return (
      <div className="space-y-3">
        <p className="text-[13px] text-muted">
          You will get a setup key for an authenticator app (1Password, Google Authenticator, Authy and others). The key is shown once.
        </p>
        {error ? <InlineError>{error}</InlineError> : null}
        <Button variant="primary" onClick={start} loading={busy}>
          Show my setup key
        </Button>
      </div>
    );
  }
  return (
    <form onSubmit={confirm} className="space-y-4">
      <CopyField label="Setup key" value={setup.secret} />
      <CopyField label="Setup link (otpauth)" value={setup.otpauth_uri} />
      <div>
        <Label htmlFor="mfa-code">Code from your app</Label>
        <Input
          id="mfa-code"
          inputMode="numeric"
          autoComplete="one-time-code"
          maxLength={8}
          value={code}
          onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
          className="max-w-48 font-mono tracking-[0.3em]"
          placeholder="000000"
        />
        <FieldHint>Add the key to your app, then enter the 6-digit code it shows. Future sign-ins will ask for a code.</FieldHint>
      </div>
      {error ? <InlineError>{error}</InlineError> : null}
      <Button type="submit" variant="primary" loading={busy} disabled={code.length < 6}>
        Turn on two-factor sign-in
      </Button>
    </form>
  );
}
