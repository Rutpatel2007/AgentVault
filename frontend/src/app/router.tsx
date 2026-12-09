import { createBrowserRouter, Navigate, type RouteObject } from "react-router";
import { AppShell } from "@/components/layout/AppShell";
import { LoginPage } from "@/pages/login/LoginPage";
import { MfaSetupPage } from "@/pages/login/MfaSetupPage";
import { SettingsPage } from "@/pages/settings/SettingsPage";
import { PlannedPage } from "@/pages/placeholder/PlannedPage";
import { NotFoundPage } from "@/pages/placeholder/NotFoundPage";

// Every console route. The gateway serves index.html for exactly these paths (see backend app/console.py);
// keep the two lists in step (CONSOLE_ROUTES there).
export const routes: RouteObject[] = [
  { path: "/login", element: <LoginPage /> },
  { path: "/setup-2fa", element: <MfaSetupPage /> },
  {
    element: <AppShell />,
    children: [
      { index: true, element: <Navigate to="/dashboard" replace /> },
      {
        path: "/dashboard",
        element: (
          <PlannedPage
            title="Overview"
            description="Spend, requests and interventions across your AI projects."
            phase="Phase 2"
            endpoints={["GET /admin/spend", "GET /admin/projects/{id}/usage", "GET /admin/monitor", "GET /admin/approvals", "GET /admin/held-runs"]}
            labTab="Gateway Monitor"
          />
        ),
      },
      {
        path: "/monitor",
        element: (
          <PlannedPage
            title="Live Monitor"
            description="Every gateway request as it is reserved, forwarded and settled."
            phase="Phase 3"
            endpoints={["GET /admin/monitor (since, agent_id, model, decision, status)", "GET /admin/requests/{id}"]}
            labTab="Gateway Monitor"
          />
        ),
      },
      {
        path: "/projects",
        element: (
          <PlannedPage
            title="Projects"
            description="Projects, their budgets and their API keys."
            phase="Phase 4"
            endpoints={["GET /admin/projects", "POST /admin/projects", "PATCH /admin/projects/{id}", "GET|POST /admin/projects/{id}/keys", "DELETE /admin/keys/{id}"]}
          />
        ),
      },
      {
        path: "/agents",
        element: (
          <PlannedPage
            title="Agents"
            description="Agents seen by the gateway, with their budgets and spend."
            phase="Phase 4"
            endpoints={["GET /admin/projects/{id}/usage", "GET /admin/spend?agent_id=", "PUT /admin/projects/{id}/budgets"]}
          />
        ),
      },
      {
        path: "/budgets",
        element: (
          <PlannedPage
            title="Budgets & Policies"
            description="Budget hierarchy and the graduated enforcement ladder."
            phase="Phase 4"
            endpoints={["GET /admin/projects/{id}/usage", "PUT /admin/projects/{id}/budgets", "PATCH /admin/projects/{id}", "GET /admin/projects/{id}/runs/{run}"]}
            labTab="Economic Ledger"
          />
        ),
      },
      {
        path: "/digital-twin",
        element: (
          <PlannedPage
            title="Digital Twin"
            description="Estimate a task's LLM cost before it runs."
            phase="Phase 5"
            endpoints={["POST /admin/projects/{id}/twin/preview", "GET /admin/projects/{id}/twin/{run}", "GET /admin/projects/{id}/prediction-accuracy"]}
            labTab="Digital Twin"
          />
        ),
      },
      {
        path: "/security-lab",
        element: (
          <PlannedPage
            title="Security Lab"
            description="Run attack scenarios against the firewall on mock providers."
            phase="Phase 5"
            endpoints={["GET /admin/lab/scenarios", "POST /admin/lab/scenarios/{name}/run", "GET /admin/lab/runs/{id}"]}
            labTab="Attack Lab"
          />
        ),
      },
      {
        path: "/audit",
        element: (
          <PlannedPage
            title="Audit & Evidence"
            description="Tamper-evident audit log and evidence packages."
            phase="Phase 5"
            endpoints={["GET /admin/audit", "GET /admin/projects/{id}/audit", "GET /admin/audit/verify", "GET /admin/projects/{id}/evidence"]}
            labTab="Evidence & Audit"
          />
        ),
      },
      {
        path: "/alerts",
        element: (
          <PlannedPage
            title="Alerts"
            description="Approvals, held runs and Slack or webhook notifications."
            phase="Phase 5"
            endpoints={["GET /admin/approvals", "POST /admin/approvals/{id}/approve|reject", "GET /admin/held-runs", "GET|POST /admin/notifications/channels"]}
            labTab="Human Approval"
          />
        ),
      },
      { path: "/settings", element: <SettingsPage /> },
      { path: "*", element: <NotFoundPage /> },
    ],
  },
];

export function makeRouter() {
  return createBrowserRouter(routes);
}
