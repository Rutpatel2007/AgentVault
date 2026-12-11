// Response shapes of the admin API, written from the backend code (see docs/frontend-backend-mapping.md).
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
  reason?: { message?: string; scope?: unknown; this_request_usd?: number } | null;
  granted_usd?: number | null;
  decided_by?: string | null;
  decided_at?: string | null;
  decision_note?: string | null;
  blocked_requests?: number | null;
}

/** GET /admin/held-runs */
export interface HeldRunSummary {
  project_id: string;
  run_id: string;
  status: string;
  created_at: string;
  task: { description?: string; complexity_level?: string } | null;
  selection?: { basis?: string; explanation?: string } | null;
  plans?: PlanView[];
}

// ---------------------------------------------------------------- Phase 2-5 shapes

export type Decision = "ALLOW" | "HOLD" | "BLOCK";
/** The graduated ladder, derived server-side by console_api.enforcement_action. */
export type LadderAction = "ALLOW" | "WARN" | "THROTTLE" | "CLAMP" | "DOWNGRADE" | "HOLD" | "BLOCK";

export interface Reason {
  code: string;
  message: string;
  action: string;
  trigger?: string | null;
  scope?: { type: string; key: string; period?: string } | null;
  observed?: Record<string, unknown> | null;
  policy?: Record<string, unknown> | null;
  by?: string;
  at?: string;
}

/** A row of GET /admin/projects/{id}/usage budgets (admin.budget_view). */
export interface Budget {
  id: string;
  scope_type: "project" | "key" | "agent" | "run";
  scope_key: string;
  parent_key: string | null;
  period: "total" | "day" | "month" | "minute";
  window_start: string | null;
  limit_usd: number | null;
  spent_usd: number;
  reserved_usd: number;
  remaining_usd: number | null;
  request_limit: number | null;
  request_count: number;
  status: "active" | "killed";
  child_count: number | null;
  child_limit: number | null;
  extension_usd: number | null;
  extension_expires_at: string | null;
  extension_approval_id: string | null;
}

/** admin.project_view */
export interface ProjectDetail extends ProjectSummary {
  allowed_models: string[] | null;
  default_max_output_tokens: number;
  max_output_tokens: number;
  allow_clamp: boolean;
  min_output_tokens: number;
  run_request_limit: number | null;
  require_run_id: boolean;
  key_daily_new_scopes: number | null;
  key_requests_per_minute: number | null;
  approval_ttl_s: number | null;
  warn_at_pct: number | null;
  downgrade_models: Record<string, string> | null;
  reasoning_effort: string | null;
  reasoning_reserve_tokens: number | null;
  run_child_limit: number | null;
  twin_policy: Record<string, unknown> | null;
  agent_budget_usd: number | null;
  run_budget_usd: number | null;
  key_daily_budget_usd: number | null;
  approval_max_extension_usd: number | null;
}

/** admin.request_view (rows of /usage requests and /requests/{id}.request) */
export interface RequestRow {
  id: string;
  project_id: string;
  api_key_id: string | null;
  agent_id: string | null;
  run_id: string | null;
  parent_run_id: string | null;
  model: string;
  requested_model: string | null;
  stream: boolean;
  decision: Decision;
  intervention: string | null;
  reasons: Reason[] | null;
  status: string;
  est_input_tokens: number | null;
  max_output_tokens: number | null;
  input_tokens: number | null;
  output_tokens: number | null;
  usage_source: string | null;
  upstream_status: number | null;
  overhead_ms: number | null;
  approval_id: string | null;
  created_at: string;
  completed_at: string | null;
  execution_mode: string | null;
  reserved_usd?: number;
  actual_usd?: number;
  reserved_micros?: number;
  actual_micros?: number | null;
  overage_micros?: number | null;
  uncertainty?: unknown;
  provider_model?: string | null;
  pricing?: Record<string, unknown> | null;
}

export interface UsageResponse {
  project: ProjectDetail;
  budgets: Budget[];
  requests: RequestRow[];
}

/** One record of GET /admin/monitor (evidence.evidence_record + overhead_ms + action). */
export interface MonitorRecord {
  request_id: string;
  created_at: string;
  completed_at: string | null;
  execution_mode: string | null;
  provenance: string;
  project_id: string;
  api_key: { id: string | null; fingerprint: string | null };
  scope: { run_id: string | null; parent_run_id: string | null; agent_id: string | null };
  decision: { decision: Decision; intervention: string | null; reasons: Reason[] | null; approval_id: string | null };
  reservation: { reserved_micros: number | null; est_input_tokens: number | null; max_output_tokens: number | null };
  provider: {
    forwarded: boolean;
    contacted: boolean | null;
    upstream_status: number | null;
    requested_model: string | null;
    forwarded_model: string | null;
    served_model: string | null;
    stream: boolean | null;
  };
  usage: { source: string | null; input_tokens: number | null; output_tokens: number | null; provenance?: string };
  cost: { actual_micros: number | null; overage_micros: number | null; provenance: string };
  settlement: { status: string; uncertainty: unknown };
  overhead_ms: number | null;
  action: LadderAction;
}

export interface MonitorResponse {
  requests: MonitorRecord[];
  server_time: string;
}

export interface TraceEvent {
  seq: number;
  stage: string;
  at: string;
  data: Record<string, unknown> | null;
}

export interface RequestDetail {
  request: RequestRow;
  evidence: MonitorRecord;
  trace: TraceEvent[];
}

export interface SpendPoint {
  t: string;
  requests: number;
  forwarded: number;
  in_flight: number;
  errors: number;
  actions: Partial<Record<LadderAction, number>>;
  reserved_usd: number;
  settled_usd: number;
}

export interface SpendResponse {
  since: string;
  until: string;
  bucket: "minute" | "hour" | "day";
  series: SpendPoint[];
  totals: SpendPoint & { active_agents: number; models: Record<string, number> | string[]; usage_sources: Record<string, number> };
}

export interface ApiKeyRow {
  id: string;
  project_id: string;
  name: string;
  key_prefix: string;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
  status: "active" | "revoked" | string;
}

export interface AuditEvent {
  id: string;
  seq: number;
  project_id: string | null;
  actor: string;
  actor_id: string | null;
  actor_role: string | null;
  auth_method: string | null;
  action: string;
  target: string | null;
  details: unknown;
  created_at: string;
  prev_hash: string | null;
  hash: string | null;
}

export interface AuditPage {
  events: AuditEvent[];
  next_before_seq: number | null;
}

export interface AuditVerify {
  ok: boolean;
  checked: number;
  unchained_legacy: number;
  head_seq: number | null;
  head_hash: string | null;
  keyed: boolean;
  first_bad_seq?: number | null;
  error?: string | null;
  [k: string]: unknown;
}

export interface LabScenario {
  name: string;
  title: string;
  kind: "attack" | "intervention" | "failure" | "demo" | string;
  description: string;
  expected: string;
  policy: Record<string, unknown>;
  source: string;
  requests?: number;
  unprotected_run?: boolean;
  live_capable?: boolean;
}

export interface LabSideSummary {
  requests: number;
  by_decision: Record<string, number>;
  reason_codes: Record<string, number>;
  provider_contacted: number;
  refused_before_provider: number;
  spent_usd: number;
  [k: string]: unknown;
}

export interface LabRun {
  id: string;
  scenario: string;
  kind: string;
  mode: "mock" | "live" | string;
  status: string;
  protected_project_id: string | null;
  unprotected_project_id: string | null;
  started_by: string | null;
  started_at: string;
  finished_at: string | null;
  error: string | null;
  definition?: LabScenario;
  summary?: {
    protected?: LabSideSummary;
    unprotected?: LabSideSummary | null;
    provenance?: string;
    spend_prevented_usd?: number | null;
    spend_prevented_pct?: number | null;
    [k: string]: unknown;
  } | null;
  log?: Array<{
    key?: string;
    run?: string | null;
    agent?: string | null;
    model?: string | null;
    status?: number | string | null;
    code?: string | null;
    decision?: string | null;
    action?: string | null;
    request_id?: string | null;
    warning?: string | null;
    retry_after?: string | number | null;
    approval_id?: string | null;
  }>;
}

export interface Channel {
  id: string;
  name: string;
  kind: "webhook" | "slack";
  project_id: string | null;
  events: string[];
  enabled: boolean;
  destination_host: string;
  signed: boolean;
  created_at: string;
}

export interface NotificationRow {
  id: string;
  channel_id: string;
  project_id: string | null;
  event: string;
  status: string;
  attempts: number;
  last_error: string | null;
  created_at: string;
  delivered_at: string | null;
}

export interface Operator {
  id: string;
  username: string;
  display_name: string | null;
  role: "viewer" | "operator" | "admin";
  disabled: boolean;
  failed_logins: number;
  locked_until: string | null;
  created_by: string | null;
  created_at: string;
  last_login_at: string | null;
  totp_enabled: boolean;
  project_ids: string[] | null;
}

export interface PlanView {
  plan_name: string;
  model: string;
  assumptions: { llm_calls?: number; input_tokens?: number; output_tokens?: number; retries?: number; steps?: number; tool_calls?: number };
  predicted_usd: number;
  lower_usd: number;
  upper_usd: number;
  uncertainty: number | null;
  quality_score: number | null;
  risk_score: number | null;
  twin_policy: { admissible: boolean; rejections: string[]; enforced: boolean } | null;
  gateway_policy: { fits: boolean; problems: string[]; run_limit_usd: number | null; run_request_limit: number | null } | null;
  selected: boolean;
}

export interface TwinPreview {
  project_id: string;
  provenance: "SIMULATED";
  stored: false;
  margin: number;
  held: boolean;
  selected_plan: string | null;
  selection: { basis?: string; explanation?: string; admissible?: string[]; rejected_alternatives?: unknown } | null;
  plans: PlanView[];
  project_remaining_usd: number | null;
  enforced_run_limit_usd: number | null;
  enforced_run_request_limit: number | null;
  twin_policy_enforced: boolean;
  explanation: string | null;
  note: string;
}

export interface PredictionAccuracy {
  completed_runs: number;
  sufficient_data: boolean;
  note: string | null;
  mape_pct: number | null;
  mean_abs_error_usd: number | null;
  median_abs_error_usd: number | null;
  underestimation_rate: number | null;
  range_coverage: number | null;
  actual_over_predicted: { p50: number | null; p90: number | null; max: number | null } | null;
  suggested_margin_p90: number | null;
  runs: Array<{ run_id: string; plan: string | null; status: string; predicted_usd: number | null; actual_usd: number | null; enforced: boolean }>;
}

export interface TwinComparison {
  run_id: string;
  status: string;
  before: {
    provenance: string;
    stored_at: string | null;
    task: Record<string, unknown> | null;
    selected_plan: string | null;
    model: string | null;
    predicted_micros: number | null;
    lower_micros: number | null;
    upper_micros: number | null;
    selection: { basis?: string; explanation?: string } | null;
  } | null;
  during: Record<string, unknown> | null;
  after: Record<string, unknown> | null;
  resolution: string | null;
  resolved_by: string | null;
  resolved_at: string | null;
}

export interface RunTree {
  run_id: string;
  parent_run_id: string | null;
  own: { spent_usd: number; requests: number; blocked: number; in_flight: number; by_agent: Record<string, unknown> };
  children_spent_usd: number;
  subtree_spent_usd: number;
  subtree_requests: number;
  budget: { limit_micros: number | null; spent_usd: number; reserved_usd: number; request_limit: number | null; request_count: number; child_count: number | null; child_limit: number | null; status: string } | null;
  budget_matches_request_log: boolean | null;
  children: RunTree[];
}

export interface Reconciliation {
  project_spent_micros: number;
  project_reserved_micros: number;
  held_reservations: number;
  consistent: boolean;
  reservations_by_status: Record<string, { count: number; reserved_micros?: number; charged_micros?: number }>;
  requests: Array<{ status: string; usage_source: string | null; count: number; actual_micros: number; overage_micros: number }>;
  [k: string]: unknown;
}
