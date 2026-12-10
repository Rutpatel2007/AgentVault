import { useEffect, useRef, useState, type FormEvent } from "react";
import { Navigate, useLocation, useNavigate } from "react-router";
import { KeyRound } from "lucide-react";
import { useAuth } from "@/services/auth/AuthContext";
import { ApiError } from "@/services/api/client";
import { Button } from "@/components/ui/button";
import { FieldHint, Input, Label } from "@/components/ui/input";
import { InlineError } from "@/components/feedback/states";
import { LogoMark } from "@/components/layout/Logo";
import { FullPageSpinner } from "@/components/layout/FullPageSpinner";

function loginMessage(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.isNetwork) return err.message + " Check that the gateway is running.";
    if (err.code === "locked") return "This account is locked for 15 minutes after repeated failed sign-ins.";
    if (err.status === 429) return "Too many sign-in attempts from this address. Wait a minute and try again.";
    if (err.code === "invalid_login") return "Invalid username, password or code.";
    return err.message;
  }
  return "Sign-in failed.";
}

export function LoginPage() {
  const { status, me, login, loginWithToken, endedReason } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const from = (location.state as { from?: string } | null)?.from ?? "/dashboard";

  const [mode, setMode] = useState<"password" | "token">("password");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [totp, setTotp] = useState("");
  const [needsCode, setNeedsCode] = useState(false);
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const codeRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (needsCode) codeRef.current?.focus();
  }, [needsCode]);

  if (status === "loading") return <FullPageSpinner label="Restoring your session" />;
  if (status === "signed_in") return <Navigate to={me?.role === "mfa_setup" ? "/setup-2fa" : from} replace />;

  async function onPassword(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(username.trim(), password, needsCode ? totp.trim() : undefined);
      setPassword("");
      navigate(from, { replace: true });
    } catch (err) {
      if (err instanceof ApiError && err.code === "mfa_required") {
        setNeedsCode(true);
        setError(null);
      } else {
        setError(loginMessage(err));
        if (needsCode) setTotp("");
      }
    } finally {
      setBusy(false);
    }
  }

  async function onToken(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await loginWithToken(token.trim());
      setToken("");
      navigate(from, { replace: true });
    } catch (err) {
      setError(err instanceof ApiError && err.isUnauthorized ? err.message : loginMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex min-h-full items-center justify-center px-4 py-12">
      <div className="w-full max-w-sm">
        <div className="mb-8 flex flex-col items-center text-center">
          <LogoMark className="size-11" />
          <h1 className="mt-4 text-xl font-semibold tracking-tight">Sign in to AgentVault</h1>
          <p className="mt-1.5 text-[13px] text-muted">Runtime economic firewall for AI agents</p>
        </div>

        <div className="rounded-lg border border-line bg-card p-6">
          {endedReason ? <div className="mb-4"><InlineError>{endedReason}</InlineError></div> : null}
          {mode === "password" ? (
            <form onSubmit={onPassword} className="space-y-4" noValidate>
              <div>
                <Label htmlFor="username">Username</Label>
                <Input id="username" autoComplete="username" autoFocus value={username} onChange={(e) => setUsername(e.target.value)} disabled={needsCode || busy} required />
              </div>
              <div>
                <Label htmlFor="password">Password</Label>
                <Input id="password" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} disabled={needsCode || busy} required />
              </div>
              {needsCode ? (
                <div>
                  <Label htmlFor="totp">Authentication code</Label>
                  <Input
                    id="totp"
                    ref={codeRef}
                    inputMode="numeric"
                    autoComplete="one-time-code"
                    pattern="[0-9]*"
                    maxLength={8}
                    value={totp}
                    onChange={(e) => setTotp(e.target.value.replace(/\D/g, ""))}
                    placeholder="6-digit code"
                    className="font-mono tracking-[0.3em]"
                  />
                  <FieldHint>Enter the current code from your authenticator app.</FieldHint>
                </div>
              ) : null}
              {error ? <InlineError>{error}</InlineError> : null}
              <Button type="submit" variant="primary" className="w-full" loading={busy} disabled={!username || !password || (needsCode && totp.length < 6)}>
                {needsCode ? "Verify and sign in" : "Sign in"}
              </Button>
              {needsCode ? (
                <button type="button" className="w-full text-center text-xs text-muted hover:text-fg" onClick={() => { setNeedsCode(false); setTotp(""); setPassword(""); }}>
                  Use a different account
                </button>
              ) : null}
            </form>
          ) : (
            <form onSubmit={onToken} className="space-y-4">
              <div>
                <Label htmlFor="token">Bootstrap admin token</Label>
                <Input id="token" type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} required autoFocus />
                <FieldHint>
                  The gateway's DOW_ADMIN_TOKEN, for first-time setup only. It stops working once an admin operator exists, unless break-glass access is turned on.
                </FieldHint>
              </div>
              {error ? <InlineError>{error}</InlineError> : null}
              <Button type="submit" variant="primary" className="w-full" loading={busy} disabled={!token.trim()}>
                Continue with token
              </Button>
            </form>
          )}
        </div>

        <div className="mt-4 text-center">
          <button
            type="button"
            className="inline-flex items-center gap-1.5 text-xs text-muted hover:text-fg"
            onClick={() => {
              setMode(mode === "password" ? "token" : "password");
              setError(null);
              setNeedsCode(false);
            }}
          >
            <KeyRound className="size-3.5" aria-hidden />
            {mode === "password" ? "Use the bootstrap admin token" : "Sign in with username and password"}
          </button>
        </div>
        <p className="mt-6 text-center text-2xs text-subtle">Your session is kept in this browser tab only and ends when you close it or sign out.</p>
      </div>
    </div>
  );
}
