import { Navigate } from "react-router";
import { ShieldCheck } from "lucide-react";
import { useAuth } from "@/services/auth/AuthContext";
import { Button } from "@/components/ui/button";
import { LogoMark } from "@/components/layout/Logo";
import { FullPageSpinner } from "@/components/layout/FullPageSpinner";
import { MfaEnrolment } from "@/pages/settings/MfaEnrolment";

// The gateway requires a second factor (DOW_REQUIRE_MFA, on in production). Until it is set up, the session can only
// enrol one: every other admin call is refused by the server, so the console shows nothing else.
export function MfaSetupPage() {
  const { status, me, refreshMe, logout } = useAuth();
  if (status === "loading") return <FullPageSpinner label="Restoring your session" />;
  if (status === "signed_out") return <Navigate to="/login" replace />;
  if (me && me.role !== "mfa_setup") return <Navigate to="/dashboard" replace />;
  return (
    <div className="flex min-h-full items-center justify-center px-4 py-12">
      <div className="w-full max-w-md">
        <div className="mb-6 flex flex-col items-center text-center">
          <LogoMark className="size-11" />
          <h1 className="mt-4 flex items-center gap-2 text-xl font-semibold tracking-tight">
            <ShieldCheck className="size-5 text-accent" aria-hidden /> Set up two-factor sign-in
          </h1>
          <p className="mt-1.5 text-[13px] text-muted">This gateway requires a second factor before you can use the console.</p>
        </div>
        <div className="rounded-lg border border-line bg-card p-6">
          <MfaEnrolment onEnabled={refreshMe} />
        </div>
        <div className="mt-4 text-center">
          <Button variant="ghost" size="sm" onClick={() => void logout()}>
            Sign out
          </Button>
        </div>
      </div>
    </div>
  );
}
