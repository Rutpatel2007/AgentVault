import { useState } from "react";
import { LogOut, ShieldCheck } from "lucide-react";
import { useAuth } from "@/services/auth/AuthContext";
import { ROLE_LABEL, can } from "@/services/auth/roles";
import { loadSession, updateSession } from "@/services/auth/session";
import { PageBody, PageHeader } from "@/components/layout/PageHeader";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { NotAvailableState } from "@/components/feedback/states";
import { formatDateTime } from "@/utils/format";
import { MfaEnrolment } from "./MfaEnrolment";

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-1 gap-1 py-3 sm:grid-cols-[180px_1fr] sm:gap-4">
      <dt className="text-[13px] text-muted">{label}</dt>
      <dd className="min-w-0 text-[13px] text-fg">{children}</dd>
    </div>
  );
}

export function SettingsPage() {
  const { me, logout } = useAuth();
  const session = loadSession();
  const [mfaOn, setMfaOn] = useState<boolean | undefined>(session?.mfaEnabled);
  if (!me) return null;
  const isSession = me.auth_method === "session";

  return (
    <>
      <PageHeader title="Settings" description="Your account and how you sign in." />
      <PageBody>
        <Card>
          <CardHeader>
            <div>
              <CardTitle>Profile</CardTitle>
              <CardDescription>Read from GET /admin/me. Roles and project scope are set by an admin.</CardDescription>
            </div>
          </CardHeader>
          <CardContent className="py-1">
            <dl className="divide-y divide-line">
              <Row label="Name">{me.name}</Row>
              <Row label="Role">
                <Badge tone={me.role === "admin" ? "accent" : "neutral"}>{ROLE_LABEL[me.role] ?? me.role}</Badge>
                <span className="ml-2 text-muted">
                  {me.role === "viewer" && "Can read budgets, usage, requests, approvals, audit and evidence."}
                  {me.role === "operator" && "Viewer, plus approvals, kill switch, key revocation and reconciliation."}
                  {me.role === "admin" && "Operator, plus projects, keys, limits, policy, charge corrections and operators."}
                </span>
              </Row>
              <Row label="Project access">{me.project_ids ? `${me.project_ids.length} project(s)` : "All projects"}</Row>
              <Row label="Signed in with">{isSession ? "Operator session" : "Bootstrap admin token (break-glass)"}</Row>
              {session?.expiresAt ? <Row label="Session expires">{formatDateTime(session.expiresAt)}</Row> : null}
            </dl>
          </CardContent>
        </Card>

        <Card id="security">
          <CardHeader>
            <div>
              <CardTitle className="flex items-center gap-2">
                <ShieldCheck className="size-4 text-accent" aria-hidden /> Two-factor sign-in
              </CardTitle>
              <CardDescription>Time-based codes (TOTP) from an authenticator app. A code can be used once.</CardDescription>
            </div>
            {mfaOn ? <Badge tone="success">On</Badge> : null}
          </CardHeader>
          <CardContent>
            {!isSession ? (
              <p className="text-[13px] text-muted">The bootstrap token has no second factor. Create an admin operator and sign in as that person.</p>
            ) : mfaOn ? (
              <p className="text-[13px] text-muted">Two-factor sign-in is on for your account. If you lose your device, an admin can reset it.</p>
            ) : (
              <MfaEnrolment
                onEnabled={() => {
                  updateSession({ mfaEnabled: true });
                  setMfaOn(true);
                }}
              />
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <div>
              <CardTitle>Sessions</CardTitle>
              <CardDescription>Sessions last 8 hours unless the gateway is configured otherwise.</CardDescription>
            </div>
          </CardHeader>
          <CardContent className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
            <NotAvailableState title="Listing your other sessions is not available in this backend version">
              Signing out here revokes this session on the server.
            </NotAvailableState>
            <Button variant="secondary" onClick={() => void logout()} className="shrink-0">
              <LogOut /> Sign out
            </Button>
          </CardContent>
        </Card>

        {can(me.role, "admin") ? (
          <Card>
            <CardHeader>
              <div>
                <CardTitle>Operators and notifications</CardTitle>
                <CardDescription>Managing operators, Slack and webhook channels arrives with the Settings and Alerts pages (Phase 5).</CardDescription>
              </div>
            </CardHeader>
            <CardContent>
              <p className="text-[13px] text-muted">
                Until then, use the <a className="text-accent hover:underline" href="/lab">Security Lab</a> (Notifications tab) or the admin API.
              </p>
            </CardContent>
          </Card>
        ) : null}
      </PageBody>
    </>
  );
}
