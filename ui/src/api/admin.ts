export type Role = "Reader" | "Contributor" | "Admin";

export interface AccessPerson {
  id: string;
  email: string | null;
  subject: string | null;
  display_name: string | null;
  role: Role;
  tenant_id: string;
  organization: string;
  granted_by: string | null;
  granted_at: string | null;
  pending: boolean;
  you: boolean;
  can_change: boolean;
}

export interface AccessOrganization {
  tenant_id: string;
  name: string;
  domains: string[];
  default_role: Role | null;
  connected_by: string | null;
  connected_at: string | null;
  sign_in_url: string | null;
  admin_consent_url: string;
}

export interface AccessList {
  knowledge_base: string;
  caller: { principal: string; role: Role; tenant_id: string };
  grantable_roles: Role[];
  people: AccessPerson[];
  organizations: AccessOrganization[];
  operator_admins: { subject: string; role: Role; tenant_id: string }[];
  home_tenant_id: string;
  sign_in_options?: { id: string; name: string; tenant_id: string }[];
}

export interface SessionPolicy {
  session_hours: number;
  session_idle_minutes: number;
  ceiling: { session_hours: number; session_idle_minutes: number };
  account_check_minutes: number;
  directory_sync: boolean;
  updated_at: string | null;
  updated_by: string | null;
}

export interface DisabledPerson {
  id: string;
  key: string;
  email: string | null;
  subject: string | null;
  display_name: string | null;
  disabled_by: string | null;
  source: "directory" | "admin";
  disabled_at: string | null;
}

export interface DisabledList {
  people: DisabledPerson[];
  count: number;
  sessions: SessionPolicy;
}

export interface UsageTotals {
  questions: number;
  searches: number;
  model_calls: number;
  input_tokens: number;
  output_tokens: number;
  cached_input_tokens: number;
  embedding_tokens: number;
  cost: number | null;
}

export interface LatencySummary {
  count: number;
  errors: number;
  mean_ms: number | null;
  p50_ms: number | null;
  p95_ms: number | null;
}

export interface UsageReport {
  knowledge_base: string;
  window: { days: number; from: string; to: string };
  currency: string | null;
  cost_visible: boolean;
  totals: UsageTotals & { active_people: number };
  latency: { answer: LatencySummary; search: LatencySummary; buckets_ms: number[] };
  by_day: (UsageTotals & { day: string })[];
  by_model: (UsageTotals & { kind: string; model: string; priced: boolean | null })[];
  by_organization: (UsageTotals & {
    tenant_id: string;
    organization: string;
    active_people: number;
  })[];
  by_channel: (UsageTotals & { channel: string })[];
  by_surface?: (UsageTotals & { surface: string; label: string })[];
  people: (UsageTotals & {
    principal: string;
    tenant_id: string;
    organization: string;
    last_active: string | null;
  })[];
  people_omitted: number;
  unpriced_models: string[];
  workspace?: string | null;
  meters?: {
    by_workspace: {
      workspace: string;
      searches: number;
      questions: number;
      chunks_indexed: number;
      chunks_stored: number | null;
      chunks_stored_on: string | null;
    }[];
    definitions: Record<string, string>;
  };
  size: {
    sources: number;
    documents: number;
    chunks: number;
    indexed_bytes: number;
    limit_gb: number | null;
    limit_used: number | null;
    full?: boolean;
  };
}

export interface FleetKnowledgeBase {
  slot: string;
  status: "free" | "claimed";
  current: boolean;
  name: string | null;
  description: string | null;
  url: string | null;
  claimed_by: string | null;
  claimed_at: string | null;
  admins: { tenant_id: string; email: string; subject: string }[];
  version: string | null;
  heartbeat_at: string | null;
  size: {
    documents: number | null;
    indexed_bytes: number | null;
    limit_gb: number | null;
    limit_used: number | null;
    full?: boolean;
  };
  usage: {
    days: number;
    questions: number;
    searches: number;
    active_people: number;
    tokens: number;
    cost: number | null;
    answer_p95_ms: number | null;
    last_active: string | null;
  } | null;
}

export interface CapacityRequest {
  id: string;
  kind: "slots" | "storage";
  slot: string;
  requested_by: string;
  quantity: number;
  reason: string | null;
  status: "open" | "approved" | "declined" | "fulfilled";
  created_at: string;
  resolved_at: string | null;
  resolved_by: string | null;
  note: string | null;
}

export interface FleetReport {
  slot: string;
  operator: boolean;
  currency: string | null;
  capacity: { slots: number; claimed: number; free: number };
  knowledge_bases: FleetKnowledgeBase[];
  requests: CapacityRequest[];
  can_create: boolean;
  can_resolve: boolean;
}

export interface UsageSelection {
  principal?: string;
  organization?: string;
  model?: string;
  modality?: string;
}

export type TraceCalls = "questions" | "actions" | "jobs" | "all";

export interface TraceRetention {
  ledger_days: number | null;
  complete: boolean;
  note: string | null;
}

export interface UsageSessionSummary {
  session: string;
  first_at: string;
  last_at: string;
  calls: number;
  errors: number;
  duration_ms: number;
  principal: string | null;
  modality: string | null;
  client?: string | null;
}

export interface UsageSessions {
  window: { days: number; from: string };
  filter: UsageSelection;
  sessions: UsageSessionSummary[];
  truncated: boolean;
  next_cursor?: string | null;
  retention: TraceRetention;
  kql: string | null;
  kql_note: string | null;
}

export interface AnswerTraceStep {
  name: string;
  detail: string;
  model: string | null;
  passages: number | null;
  duration_seconds: number | null;
  input_tokens: number | null;
  output_tokens: number | null;
}

export interface AnswerTrace {
  models?: { chat: string | null; decision: string | null };
  routing?: { mode?: string; outcome?: string; selected?: string | null; decision_model?: string | null } | null;
  route?: { intent?: string; depth?: string; visual?: string } | null;
  workflow?: string | null;
  degraded?: boolean;
  citations?: number;
  tokens?: { input_tokens: number; output_tokens: number };
  server_ms?: number | null;
  steps?: AnswerTraceStep[];
}

export interface UsageCall {
  trace_id: string;
  span_id: string;
  operation: string;
  modality: string;
  principal: string | null;
  organization: string | null;
  started_at: string;
  duration_ms: number | null;
  status: string;
  question: string | null;
  answer: string | null;
  result_count: number | null;
  answer_trace: AnswerTrace | null;
  http_status: number | null;
  depth?: number;
  parent_span_id?: string | null;
  kind?: string | null;
  route?: string;
  method?: string;
  client?: string | null;
  job_id?: string;
  action?: Record<string, unknown>;
  cost?: { micros: number; amount: number; unpriced_models: string[] };
  error?: string;
  client_disconnected?: boolean;
  declared_modality?: string;
}

export interface UsageSession {
  session: string;
  window: { days: number; from: string };
  filter?: { calls: TraceCalls; match: string | null };
  first_at: string;
  last_at: string;
  calls: UsageCall[];
  truncated: boolean;
  retention: TraceRetention;
  kql: string;
}

export interface RegionControls {
  knowledge_base: string;
  can_change: boolean;
  access: {
    suspended: boolean;
    reason: string | null;
    since: string | null;
    by: string | null;
  };
  spend: {
    month: string;
    resets_on: string;
    currency: string | null;
    spent: number | null;
    limit: number | null;
    default_limit: number | null;
    custom_limit: boolean;
    remaining: number | null;
    percent_used: number | null;
    reached: boolean;
    enforced: boolean;
    unpriced_models: string[];
    note: string | null;
  };
  deep_research: {
    answer_spend_limit: number | null;
    default_answer_spend_limit: number | null;
    custom_answer_spend_limit: boolean;
    currency: string | null;
    wrap_up_percent: number;
    enforced: boolean;
    max_concurrent: number;
    default_max_concurrent: number;
    custom_max_concurrent: boolean;
    note: string | null;
  };
  answers?: {
    max_concurrent: number;
    default_max_concurrent: number;
    custom_max_concurrent: boolean;
    max_allowed: number;
    wait_seconds: number;
    request_limit: number | null;
    note: string | null;
  };
  updated_at: string | null;
  updated_by: string | null;
}

export interface RegionControlsChange {
  suspended?: boolean;
  reason?: string | null;
  monthly_spend_limit?: number | null;
  deep_answer_spend_limit?: number | null;
  max_concurrent_deep_answers?: number | null;
  max_concurrent_answers?: number | null;
}

export interface ModelPrice {
  input: number | null;
  output: number | null;
  cached_input: number | null;
}

export interface ModelPrices {
  knowledge_base: string;
  currency: string;
  unit: string;
  models: {
    id: string;
    kind: "chat" | "decision" | "embedding";
    label: string;
    model: string;
    catalog: ModelPrice;
    override: Partial<ModelPrice> | null;
    effective: ModelPrice | null;
  }[];
  history: { at: string; by: string; model: string; from: ModelPrice | null; to: ModelPrice | null }[];
  updated_at: string | null;
  updated_by: string | null;
  note: string;
}

export interface TelemetryDestinationRow {
  id: "prometheus" | "stdout" | "otlp" | "azure_monitor";
  label: string;
  kind: string;
  configured: boolean;
  where: string;
  detail: string;
  protocol?: string | null;
  headers?: string[] | string;
  logs_where?: string | null;
  sdk_installed?: boolean;
  exporting?: boolean;
  log_export?: boolean;
  sample_ratio?: number;
  via?: string | null;
}

export interface TelemetryTestResult {
  destination: string;
  ok: boolean;
  outcome: "sent" | "not_configured" | "refused" | "unreachable" | "unavailable";
  message: string;
  trace_id: string;
  via?: string;
  through?: string;
  endpoint?: string;
  elapsed_ms?: number;
  status_code?: number;
  query?: string;
}

export interface TelemetryQuery {
  label: string;
  kql: string;
}

export interface TelemetrySignal {
  kind: string;
  name: string;
  detail: string;
}

export type ModelTotals = Omit<UsageTotals, "questions" | "searches">;

export interface ChannelCost {
  channel: string;
  metered?: boolean;
  note?: string;
  error?: string;
  window?: { days: number; from: string; to: string };
  cost_visible?: boolean;
  currency?: string | null;
  totals?: ModelTotals;
  by_model?: (ModelTotals & { kind: string; model: string })[];
  unpriced_models?: string[];
}

export interface ExtensionTelemetry {
  id: string;
  label: string;
  admin_tab?: string | null;
  headline?: { label: string; value: string; note?: string | null }[];
  signals?: TelemetrySignal[];
  queries?: TelemetryQuery[];
  error?: string;
  cost?: ChannelCost;
}

export interface TelemetryStatus {
  knowledge_base: string;
  generated_at: number;
  window_hours: number;
  can_test: boolean;
  addresses_shown: boolean;
  answered_by: {
    service_name: string | null;
    role: string | null;
    instance: string;
    container_app: string | null;
    container_app_revision: string | null;
  };
  recording: {
    service_name: string;
    sample_ratio: number;
    ui_events: boolean;
    usage_metering: boolean;
    interaction_ledger: boolean;
    stage_sample_rate: number;
    log_export: boolean;
  };
  exported_off_box: boolean;
  destinations: TelemetryDestinationRow[];
  signals: TelemetrySignal[];
  queries: TelemetryQuery[];
  extensions: ExtensionTelemetry[];
}
