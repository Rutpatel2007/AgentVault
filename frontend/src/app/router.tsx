import { lazy, Suspense, type ComponentType, type ReactNode } from "react";
import { createBrowserRouter, Navigate, type RouteObject } from "react-router";
import { AppShell } from "@/components/layout/AppShell";
import { LoginPage } from "@/pages/login/LoginPage";
import { MfaSetupPage } from "@/pages/login/MfaSetupPage";
import { NotFoundPage } from "@/pages/placeholder/NotFoundPage";
import { LoadingRows } from "@/components/feedback/states";

// Pages load on demand so the first screen (sign-in) stays small. Charts (Recharts) only load with the pages that use them.
function page<T>(load: () => Promise<T>, name: keyof T): ReactNode {
  const C = lazy(() => load().then((m) => ({ default: m[name] as unknown as ComponentType })));
  return (
    <Suspense fallback={<LoadingRows rows={8} />}>
      <C />
    </Suspense>
  );
}

// Every console route. The gateway serves index.html for exactly these paths (see backend app/console.py);
// keep the two lists in step (CONSOLE_ROUTES there). Detail views use query parameters, not sub-paths.
export const routes: RouteObject[] = [
  { path: "/login", element: <LoginPage /> },
  { path: "/setup-2fa", element: <MfaSetupPage /> },
  {
    element: <AppShell />,
    children: [
      { index: true, element: <Navigate to="/dashboard" replace /> },
      { path: "/dashboard", element: page(() => import("@/pages/dashboard/OverviewPage"), "OverviewPage") },
      { path: "/monitor", element: page(() => import("@/pages/monitor/MonitorPage"), "MonitorPage") },
      { path: "/projects", element: page(() => import("@/pages/projects/ProjectsPage"), "ProjectsPage") },
      { path: "/agents", element: page(() => import("@/pages/agents/AgentsPage"), "AgentsPage") },
      { path: "/budgets", element: page(() => import("@/pages/budgets/BudgetsPage"), "BudgetsPage") },
      { path: "/digital-twin", element: page(() => import("@/pages/twin/DigitalTwinPage"), "DigitalTwinPage") },
      { path: "/security-lab", element: page(() => import("@/pages/lab/SecurityLabPage"), "SecurityLabPage") },
      { path: "/audit", element: page(() => import("@/pages/audit/AuditPage"), "AuditPage") },
      { path: "/alerts", element: page(() => import("@/pages/alerts/AlertsPage"), "AlertsPage") },
      { path: "/settings", element: page(() => import("@/pages/settings/SettingsPage"), "SettingsPage") },
      { path: "*", element: <NotFoundPage /> },
    ],
  },
];

export function makeRouter() {
  return createBrowserRouter(routes);
}
