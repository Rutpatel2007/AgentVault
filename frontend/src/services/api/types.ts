// Response shapes of the admin API, written from the backend code (see FRONTEND_BACKEND_MAPPING.md).
// Only fields the console reads are typed; the backend may return more.

export type Role = "viewer" | "operator" | "admin" | "mfa_setup";
export type AuthMethod = "session" | "bootstrap_token" | "local_cli";

/** GET /admin/me */
export interface Me {
  name: string;
  role: Role;
  auth_method: AuthMethod;
  operator_id: string | null;
  project_ids: string[] | null;
}

/** POST /admin/login */
export interface LoginResponse {
  token: string;
  session_id: string;
  expires_at: string;
  username: string;
  role: Role;
  mfa_enabled: boolean;
}

/** POST /admin/mfa/setup */
export interface MfaSetupResponse {
  secret: string;
  otpauth_uri: string;
}

/** GET /health/ready (200 or 503, same body) */
export interface ReadyResponse {
  status: "ready" | "not_ready";
  checks: { database: string; schema: string; reconciler: string; provider: string };
  environment: string;
  execution_mode: string;
}

/** GET /health */
export interface HealthResponse {
  status: string;
  service: string;
  version: string;
}

/** GET /admin/projects */
export interface ProjectSummary {
  id: string;
  name: string;
  status: "active" | "suspended" | string;
  provider_mode: "provider" | "mock";
  created_at: string;
}

/** GET /admin/approvals (cross-project) */
export interface ApprovalSummary {
  id: string;
  project_id: string;
  status: string;
  scope_type: string;
  scope_key: string;
  period: string;
  spent_usd: number | null;
  limit_usd: number | null;
  suggested_usd: number | null;
  created_at: string;
  expires_at: string | null;
  projected_usd: number | null;
  requested_by: { run_id: string | null; parent_run_id: string | null; agent_id: string | null; model: string | null } | null;
}

/** GET /admin/held-runs */
export interface HeldRunSummary {
  project_id: string;
  run_id: string;
  status: string;
  created_at: string;
  task: { description?: string } | null;
}
