import type { MediaPlace, VideoOffer } from "./media";
import type { AgentQuestion } from "./agents";
import type { VisibilityToken } from "../activity/receipt";

export type { VisibilityAnswer, VisibilityToken } from "../activity/receipt";

export interface GraphNode {
  id: string;
  type?: string;
  label?: string;
  relative_path?: string;
  source_id?: string;
  hash?: string;
  summary?: string;
  provenance?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface GraphLink {
  source: string;
  target: string;
  key?: number;
  type?: string;
  confidence?: number;
  [key: string]: unknown;
}

export interface NodeLinkGraph {
  nodes: GraphNode[];
  links: GraphLink[];
  total_nodes?: number;
  total_links?: number;
  matched_nodes?: number;
  filtered?: boolean;
  truncated?: boolean;
}

export interface GraphSlice {
  node_id: string;
  depth: number;
  nodes: GraphNode[];
  links: GraphLink[];
  depths?: Record<string, number>;
  truncated?: boolean;
}

export interface NeighborEntry {
  node_id: string;
  depth: number;
  edge_types: string[];
  path: string[];
  node: GraphNode;
}

export interface NeighborsResponse {
  node_id: string;
  depth: number;
  neighbors: NeighborEntry[];
}

export interface ExplainResponse {
  wiki?: { slug: string; title: string; summary?: string };
  node_id: string;
  type?: string;
  label?: string;
  explanation: string;
  provenance?: Record<string, unknown>;
  node?: GraphNode;
}

export interface SourceHealth {
  percent: number | null;
  status: string;
  readable: number;
  unreadable: number;
  dropped: number;
  as_of?: string | null;
  unreadable_sample: { path: string; error?: string | null }[];
  rescue?: SourceRescue | null;
}

export interface SourceRescue {
  job_id: string;
  pages: number;
  of: number;
  by: string;
  at: string;
  text: string;
}

export interface BrowserJob {
  job_id: string;
  knowledge_base: string;
  source: string;
  site: string;
  pages: number;
  status: string;
  readers: string;
  private_until_checked: boolean;
  every_sync: boolean;
  pages_read: number;
  read_by?: string | null;
  read_at?: string | null;
}

export interface SourceRecord {
  id: string;
  name: string;
  type: string;
  path: string;
  enabled: number | boolean;
  config_json?: string;
  last_status?: string;
  health?: SourceHealth | null;
  last_indexed_at?: string;
  checkpoint?: Record<string, unknown> | null;
  uploaded_archives?: string[];
  owned?: boolean;
  syncing?: boolean;
  sync_error?: string | null;
  job?: JobRecord | null;
  progress?: SourceProgress | null;
  owner?: string | null;
  repository?: {
    managed?: boolean;
    remote_url?: string;
    requested_ref?: string | null;
    tracking_ref?: string;
    branch?: string;
    local_commit?: string;
    remote_commit?: string;
    indexed_commit?: string;
    fresh?: boolean;
  };
  [key: string]: unknown;
}

export interface SourceTypeInfo {
  id: string;
  label: string;
  description: string;
  path_role: "required" | "unused";
  builtin: boolean;
  managed?: boolean;
}

export interface SourceTypeCatalog {
  types: SourceTypeInfo[];
  placeholder_path: string;
}

export interface SourceWritePayload {
  name?: string;
  type?: string;
  path?: string;
  description?: string;
  enabled?: boolean;
  max_depth?: number | null;
  include?: string[];
  exclude?: string[];
  repo?: Record<string, unknown>;
  chunking?: Record<string, unknown>;
  taxonomy?: Record<string, unknown>;
  sync?: Record<string, unknown>;
  connector?: Record<string, unknown>;
  urls?: string[];
  sync_now?: boolean;
  sync_mode?: string;
  wait?: boolean;
}

export interface FsEntry {
  name: string;
  path: string;
  is_dir: boolean;
  mounted?: boolean;
}

export interface FsListing {
  path: string | null;
  parent: string | null;
  roots: string[];
  entries: FsEntry[];
}

export interface ConfigResponse {
  path: string;
  effective: Record<string, any>;
  raw_yaml: string | null;
  profiles: string[];
}

export type SearchMode = "hybrid" | "text" | "graph" | "vector";

export interface HitProvenance {
  source_id?: string;
  source_type?: string;
  path?: string;
  relative_path?: string;
  heading_path?: string;
  [key: string]: unknown;
}

export interface SearchResultItem {
  node_id?: string;
  provenance?: HitProvenance;
  kind?: "node" | "relationship" | "chunk";
  type?: string;
  title?: string;
  label?: string;
  relative_path?: string;
  source_id?: string;
  summary?: string;
  score?: number;
  match?: string;
  edge_type?: string;
  source?: string;
  target?: string;
  source_label?: string;
  target_label?: string;
  [key: string]: unknown;
}

export interface SearchResponse {
  results: SearchResultItem[];
  mode?: SearchMode;
  coverage?: SearchCoverage;
  counts?: { text?: number; graph?: number; vector?: number; returned?: number };
  [key: string]: unknown;
}

export interface SyncResult {
  source_id: string;
  request_id?: string;
  indexed_artifacts: number;
  skipped_artifacts: number;
  graph_nodes: number;
  graph_edges: number;
  status: string;
  error?: string;
}

export interface Overview {
  knowledge_base: string;
  kind?: string;
  name: string;
  description?: string;
  version: string;
  sources: SourceRecord[];
  source_count: number;
  indexed_artifacts: number;
  chunk_count: number;
  node_counts: Record<string, number>;
  total_nodes: number;
  total_links?: number;
  has_content: boolean;
  config_path: string;
}

export interface CompositionOverview {
  knowledge_base: string;
  name: string;
  kind: string;
  origins: string[];
  selectors: Record<string, unknown>[];
  file_count: number;
  revision: number | null;
  digest: string;
  description?: string;
}

export type AssistantProviderId = "anthropic" | "openai" | "gemini" | "azure";

export interface AssistantProvider {
  id: AssistantProviderId;
  label: string;
  default_model: string;
  api_key_env: string;
  key_hint: string;
  env_key_present: boolean;
}

export interface AssistantSession {
  provider: string;
  model: string | null;
  expires_at: string;
}

export interface CatalogModel {
  id: string;
  label: string;
  family: string | null;
  model: string;
  description: string | null;
  default: boolean;
  available: boolean;
  provider?: string;
  reasoning_level?: "low" | "medium" | "high" | null;
}

export interface ModelRoutingPolicy {
  mode: "off" | "openai" | "anthropic" | "custom";
  models: string[];
  criteria: string;
  reasoning_levels: Record<string, "low" | "medium" | "high">;
}

export interface ModelRoutingSettings {
  settings: ModelRoutingPolicy;
  defaults: ModelRoutingPolicy;
  can_save: boolean;
}

export interface ModelCatalog {
  routing: ModelRoutingSettings;
  selectable: boolean;
  chat: CatalogModel[];
  default_chat: string | null;
  decisions: (CatalogModel & { api: string })[];
  default_decision: string | null;
  deployment_defaults?: { chat: string | null; decision: string | null };
  can_set_defaults?: boolean;
  embeddings: (CatalogModel & { dimensions: number | null; active: boolean })[];
  embedding: {
    active: string | null;
    model: string | null;
    dimensions: number | null;
    state: string;
    ready: boolean;
    can_change: boolean;
    spaces?: {
      serving: string;
      building: {
        embedding: string;
        state: string;
        built: number;
        expected: number;
        note: string | null;
      } | null;
      previous: { embedding: string; kept_until: string | null } | null;
    } | null;
  };
}

export interface AssistantStatus {
  enabled: boolean;
  providers: AssistantProvider[];
  configured_provider: string | null;
  configured_model: string | null;
  allow_session_keys: boolean;
  session: AssistantSession | null;
  ready: boolean;
  credential_source: "session" | "environment" | null;
  keywords?: AnswerKeyword[];
}

export interface VoiceStatus {
  available: boolean;
  reason: string | null;
  model: string | null;
  max_seconds: number;
  sample_rate: number;
}

export interface VoiceSession {
  client_secret: string;
  expires_at: number | null;
  model: string;
  websocket_url: string;
  sample_rate: number;
  max_seconds: number;
  transport?: "direct" | "relay";
}

export interface AnswerKeyword {
  keyword: string;
  aliases: string[];
  kind: "agent" | "inventory" | "search" | "form" | "depth" | "visual" | "scope" | "remove" | "intent" | "watch" | "command" | "live" | "live_source" | "web" | "as_of";
  group: string;
  summary: string;
  example: string;
  anywhere: boolean;
}

export interface InventoryPage {
  number: number;
  size: number;
  total: number;
  pages: number;
  next_question: string | null;
  previous_question: string | null;
  endpoint: "/documents" | "/documents/links" | "/documents/tree";
  params: Record<string, string | string[] | boolean>;
}

export interface InventoryDocument {
  id: string;
  source: string;
  path: string;
  type?: string;
  extension?: string;
  size_bytes?: number | null;
  last_indexed_at?: string | null;
}

export interface InventoryLink {
  from: { id: string; source: string; path: string };
  to: { id: string; source: string; path: string };
  edge_types: string[];
  cross_source: boolean;
}

export interface InventoryListingPage {
  documents?: InventoryDocument[];
  links?: InventoryLink[];
  total: number;
  pagination: { limit: number; offset: number; returned: number; has_more: boolean };
}

export interface Citation {
  place?: MediaPlace;
  index: number;
  node_id?: string;
  chunk_id?: string;
  title: string;
  relative_path?: string;
  source_id?: string;
  type?: string;
  score?: number;
  snippet: string;
  used: boolean;
  heading_path?: string;
  memory?: CitationMemory;
  artifact?: CitationMemory & { semantic_type?: string };
  origin?: "attachment" | "live" | "capture" | "added" | "trail" | "agent" | "served";
  knowledge_base?: string;
  served_by?: string;
  part?: string;
  cite?: string;
  capture?: { capture_id: string; url: string; note: string; captured_at: string };
  highlight?: { seq: number; exact: string; note: string; anchored: "exact" | "moved" };
  attribution?: { label: string; said?: string; name?: string; open?: string; original?: { title?: string; relative_path?: string } };
  receipt_id?: string;
  item_id?: string;
  url?: string;
  site?: string;
  read_at?: string;
  as_of?: string;
  version?: PastVersionMark;
}

export interface PastVersionMark {
  from: string | null;
  current: boolean;
  removed_since: boolean;
}

export interface AsOf {
  instant: string;
  complete_from: string | null;
  complete: boolean;
  notes: string[];
}

export interface DocumentVersion {
  as_of: string | null;
  from: string | null;
  to: string | null;
  current: boolean;
  sha256: string | null;
  size_bytes: number | null;
  ended_because: string | null;
  origin: "indexed" | "exa_snapshot";
}

export interface DocumentVersions {
  document: { id: string; source: string; path: string; url: string | null; indexed_now: boolean; past_pages: boolean };
  versions: DocumentVersion[];
  total: number;
  history: { enabled: boolean; complete_from: string | null; keep_days: number | null };
}

export interface PastPages {
  source: string;
  as_of: string;
  dry_run: boolean;
  asked: number;
  remaining: number;
  already_held: number;
  stored: { path: string; url: string; from: string; to: string }[];
  missing: { url: string; reason: string }[];
  refused: { path: string; url: string; reason: string }[];
  estimate_dollars: number;
  cost_dollars: number;
}

export interface LiveSourceRow {
  name: string;
  key: string;
  adapter: "mcp" | "http" | "a2a";
  mode: "live" | "keep_cited" | "sync_selected";
  endpoint: string | null;
  connection: string | null;
  description: string | null;
  calls?: { calls_24h: number; outcomes_24h: Record<string, number>; mean_ms_24h: number | null };
}

export interface LiveSourceList {
  enabled: boolean;
  default: "include" | "exclude";
  sources: LiveSourceRow[];
}

export interface AttachmentState {
  receipt_id: string;
  relative_path: string;
  source_name: string;
  artifact_id?: string | null;
  state: "reading" | "indexed" | "waiting" | string;
  read?: boolean;
  reason?: string;
}

export interface AttachResult {
  accepted: { receipt_id: string; relative_path: string }[];
  rejected?: { relative_path: string; reason?: string; code?: string }[];
  attachments: string[];
  syncing?: unknown;
  next?: string;
}

export interface AttachmentConfirmation {
  status: "pending" | "confirmed" | "updated";
  receipts?: string[];
  cited?: string[];
  next?: string;
}

export interface ConfirmResult {
  status: "pending" | "confirmed" | "updated";
  attachments: AttachmentState[];
  missing?: string[];
  answer?: ChatAnswer;
}

export interface WebResearchSettings {
  settings: {
    mode: WebResearchMode;
    keep: boolean;
    max_pages: number;
    results_per_search: number;
    providers: string[];
    exa_type: string;
    exa_passages: boolean;
    exa_monthly_cap_dollars: number | null;
    exa_over_cap: "fallback" | "refuse";
  } & Record<
    string,
    unknown
  >;
  defaults: Record<string, unknown>;
  changed: string[];
  changeable: string[];
  modes: WebResearchMode[];
  connected: boolean;
  provider: string;
  providers: string[];
  searxng_connected?: boolean;
  exa?: ExaStatus;
  key: string;
  source: string;
  updated_at?: string | null;
  updated_by?: string | null;
  scope?: "workspace" | "knowledge_base";
  per_knowledge_base?: string[];
  knowledge_base?: string;
  overrides?: string[];
}

export interface ExaStatus {
  connected: boolean;
  connection: string;
  reason: string;
  month: string;
  spent_dollars: number;
  cap_dollars: number | null;
  workspace_spent_dollars: number;
  workspace_cap_dollars: number | null;
  over_cap: boolean;
}

export interface ExaWebsetPreview {
  webset_id: string;
  title: string;
  status: string;
  entity: string;
  criteria: string[];
  enrichments: { id: string; title: string; description: string; format: string; contact: boolean }[];
  item_count?: number;
  websets_available: boolean;
}

export interface ExaWebsetLinked {
  registered: boolean;
  source: { name: string; type: string; knowledge_base: string; webset_id: string; table_name: string; connection: string; tables: string[] };
  preview: ExaWebsetPreview;
  next: string;
}

export interface WebSearchWorkspace {
  settings: { exa_connection: string; exa_workspace_monthly_cap_dollars: number | null; exa_features: string[] };
  defaults: Record<string, unknown>;
  changed: string[];
  changeable: string[];
  features: string[];
  connection: { name: string; connected: boolean; checked: string | null; detail: string };
  updated_at?: string | null;
  updated_by?: string | null;
}

export interface ExaCall {
  id: string;
  at: string;
  workspace: string;
  knowledge_base: string;
  principal: string | null;
  caller: string | null;
  feature: string;
  endpoint: string;
  search_type: string | null;
  resolved_type: string | null;
  category: string | null;
  query: string | null;
  redacted: boolean;
  requested: number | null;
  results: number | null;
  cost_dollars: number | null;
  cost_micros: number | null;
  cost_source: string | null;
  latency_ms: number | null;
  outcome: string;
  error: string | null;
  request_id: string | null;
}

export interface ExaCallsPage {
  calls: ExaCall[];
  next: string | null;
  workspace: string | null;
  days: number;
}

export interface ExaSpendTotals {
  calls: number;
  results: number;
  cost_dollars: number;
  estimated_dollars: number;
  failed: number;
}

export interface ExaSpend {
  days: number;
  month: string;
  totals: ExaSpendTotals;
  by_workspace: (ExaSpendTotals & { workspace: string })[];
  by_knowledge_base: {
    workspace: string;
    knowledge_base: string;
    calls: number;
    cost_dollars: number;
    month_cost_dollars: number | null;
    cap_dollars: number | null;
    over_cap: boolean;
  }[];
  by_feature: (ExaSpendTotals & { feature: string })[];
  by_day: (ExaSpendTotals & { day: string })[];
  by_outcome: Record<string, number>;
}

export interface ExaCallsQuery {
  knowledge_base?: string;
  feature?: string;
  workspace?: string;
  days?: number;
  limit?: number;
  before?: string;
}

export type WebResearchMode = "off" | "fallback" | "always" | "agentic";

export interface CitationMemory {
  record_id?: string;
  scope?: MemoryScope;
  subject?: string | null;
  kind?: string;
  asserted_at?: string;
}

export type MemoryScope = "session" | "user" | "org";

export type MemoryMode = "auto" | "off" | "only" | "prefer";

export interface GraphFact {
  subject: string;
  subject_id: string;
  predicate: string;
  predicate_passive?: string;
  edge_type: string;
  object: string;
  object_id: string;
  object_type: string;
  confidence?: number;
}

export interface QueryFanoutTiming {
  mode: string;
  phase: "search" | "embedding" | "rerank" | "facts" | "figures";
  query_index?: number | null;
  query_label?: string;
  query_count?: number;
  duration_seconds: number;
  passages?: number;
  items?: number;
  failed?: boolean;
}

export interface WorkflowStep {
  name: string;
  detail: string;
  passages: number;
  duration_seconds?: number | null;
  input_tokens?: number | null;
  output_tokens?: number | null;
  model?: string | null;
  fanout_timings?: QueryFanoutTiming[];
}

export interface WorkflowInfo {
  name: string;
  label: string;
  description: string;
  builtin: boolean;
}

export interface WorkflowCatalog {
  workflows: WorkflowInfo[];
  configured: string;
  active: string;
  agent_extra_installed: boolean;
  options: Record<string, unknown>;
  option_defaults: Record<string, Record<string, unknown>>;
}

export interface EmbeddingsProvider {
  id: string;
  label: string;
  needs_key: boolean;
  description: string;
}

export interface VectorStoreProvider {
  id: string;
  label: string;
  available: boolean;
  hint: string | null;
}

export interface EmbeddingsStatus {
  enabled: boolean;
  active: boolean;
  provider: string;
  model: string;
  base_url: string;
  api_key_env: string;
  api_key_present: boolean;
  dimensions: number | null;
  batch_size: number;
  store_provider: string;
  store_path: string;
  vector_count: number;
  chunk_count: number;
  coverage: number;
  dimensions_on_disk: number | null;
  store_error: string | null;
  providers: EmbeddingsProvider[];
  store_providers: VectorStoreProvider[];
  wrote_config?: boolean;
  vectors_invalidated?: boolean;
  vectors_dropped?: number;
  reindex?: { embedded_chunks: number; artifacts_scanned: number; vector_count: number };
  embedded_chunks?: number;
  artifacts_scanned?: number;
}

export interface ArtifactSettings {
  enabled: boolean;
  auto_save: boolean;
  index_on_save: boolean;
  index_interval_seconds: number;
  yield_to_content: boolean;
  retention_days: number;
  retention_kinds: string[];
  job_retention_days: number;
  taxonomy_enabled: boolean;
}

export interface ArtifactSettingsView {
  settings: ArtifactSettings;
  defaults: ArtifactSettings;
  changed: string[];
  updated_at?: string | null;
  updated_by?: string | null;
}

export interface QuotedValidity {
  state: "confirmed" | "changed" | "unavailable" | "read_once";
  checked_at: string | null;
  passages: number;
  confirmed: number;
  no_longer_provable: number[];
  note: string;
}

export interface ArtifactWiki {
  pages: { slug: string; title: string; documents: number; summary?: string }[];
  total: number;
}

export interface ArtifactSummary {
  validity?: QuotedValidity;
  revision_id?: string;
  publication_status?: string;
  id: string;
  bulk_supported?: boolean;
  semantic_type?: string | null;
  kind: "files" | "report" | "thread" | "draft";
  title: string;
  created_at: string;
  owner: string | null;
  source: string | null;
  folder: string | null;
  files: { name: string; language: string | null; previewable: boolean; binary?: boolean; description?: string; media_type?: string; bytes?: number }[];
  has_visual: boolean;
  conversation_id?: string | null;
  channel?: string | null;
  archived_at?: string | null;
  index_status?: "indexed" | "pending" | "archived" | null;
  trace?: { intent?: string | null; accepted?: boolean | null; degraded?: boolean | null; trace_id?: string | null } | null;
}

export interface ArtifactFile {
  name: string;
  language: string | null;
  content?: string;
  content_base64?: string;
}

export interface Artifact extends ArtifactSummary {
  knowledge_base: string;
  payload: {
    question?: string;
    summary?: string | null;
    answer?: string;
    files: ArtifactFile[];
    not_covered?: string | null;
  };
}

export interface ConflictSide {
  index?: number | null;
  document?: string | null;
  source?: string | null;
  path?: string | null;
  title?: string | null;
  quote?: string | null;
  modified_at?: string | null;
  indexed_at?: string | null;
}

export interface EvidenceConflict {
  id: string;
  type: "conflicting" | "opinions" | "outdated" | "misinformation" | string;
  label: string;
  probability: number;
  claim?: string | null;
  a: ConflictSide;
  b: ConflictSide;
  newer?: "a" | "b" | null;
  status: "open" | "resolved";
  judged_at?: string;
  model?: string | null;
  resolution?: { action: string; side?: string | null; note?: string | null; by?: string | null; at?: string | null } | null;
}

export interface ConflictPage {
  knowledge_base: string;
  status: string;
  total: number;
  offset: number;
  limit: number;
  conflicts: EvidenceConflict[];
  next_offset: number | null;
}

export interface AnswerReceipt {
  seconds: number;
  model_calls: number;
  input_tokens: number;
  cached_input_tokens: number;
  cached_share: number | null;
  output_tokens: number;
  reused: boolean;
  steps: { name?: string; seconds: number; model?: string | null; calls: number }[];
  cost?: { usd: number; priced_calls: number; unpriced_models: string[] };
}

export interface AnswerReuseSettings {
  mode: "off" | "auto";
  ttl_seconds: number;
  modes: ("off" | "auto")[];
  changed: string[];
  updated_at?: string | null;
  updated_by?: string | null;
  stored: { answers: number; hits: number };
  scope?: "workspace" | "knowledge_base";
  per_knowledge_base?: string[];
  knowledge_base?: string;
  overrides?: string[];
}

export interface ResearchPlan {
  effort: "low" | "medium" | "high";
  steps: {
    name?: string | null;
    detail?: string | null;
    seconds?: number | null;
    passages?: number | null;
    model?: string | null;
    calls?: number | null;
    tokens: number;
  }[];
  outside: { name: string; detail?: string | null; seconds?: number | null }[];
  live: { name: string; calls: number; results: number; outcomes: Record<string, number> }[];
  web: { searches: number; pages_read: number; pages_refused: number };
  budget: {
    calls: number;
    max_calls: number;
    seconds: number;
    max_seconds: number;
    refused: Record<string, number>;
  };
  held_back: Record<string, number>;
  cooling_off: string[];
  degraded: string[];
  cost?: { usd: number; priced_calls: number; unpriced_models: string[] };
}

export interface SearchCoverage {
  meaning: "full" | "partial" | "none";
  keyword: string;
  graph: string;
  parts: { knowledge_base: string; status: string; note: string; passages_waiting?: number }[];
}

export interface AnswerOrigin {
  knowledge_base: string;
  origin: "own" | "served";
  by?: string | null;
  answered: boolean;
  passages?: number;
  code?: string;
  detail?: string;
  resets_at?: string;
}

export interface TimedStage {
  stage: string;
  start_ms: number;
  ms: number;
  within?: string;
  outcome?: string;
  model?: string | null;
  model_calls?: number;
  input_tokens?: number;
  cached_input_tokens?: number;
  uncached_input_tokens?: number;
  output_tokens?: number;
}

export interface AnswerTimings {
  total_ms: number;
  named_ms: number;
  unnamed_ms: number;
  unnamed_share: number;
  stages: TimedStage[];
  first_passages_ms?: number;
  first_words_ms?: number;
}

export interface FoundPassages {
  found: number;
  passages: {
    title: string;
    relative_path?: string | null;
    source_id?: string | null;
    node_id?: string | null;
    chunk_id?: string | null;
    heading_path?: string | null;
    preview: string;
  }[];
}

export interface LateChecks {
  answer: string;
  status: "running" | "done" | "failed" | "interrupted";
  checks: string[];
  conflicts?: ChatAnswer["conflicts"];
  steps?: WorkflowStep[];
  note?: string;
  acceptance?: Record<string, unknown> | null;
  seconds?: number;
}

export interface SpeedStage {
  kind: string;
  surface: string;
  stage: string;
  count: number;
  p50_ms: number | null;
  p95_ms: number | null;
}

export interface SpeedReport {
  knowledge_base: string;
  days: number;
  since: string;
  precision: string;
  stages: SpeedStage[];
}

export interface ChatAnswer {
  timings?: AnswerTimings;
  late?: LateChecks;
  cut_off?: string[];
  loading?: LoadingSource[];
  origins?: AnswerOrigin[];
  coverage?: SearchCoverage;
  as_of?: AsOf;
  termination_reason?: string;
  insufficient_evidence?: boolean;
  research_plan?: ResearchPlan;
  live?: { questions?: AgentQuestion[] };
  conflicts?: { mode: string; checked: number; judged: number; reused: number; pairs: EvidenceConflict[]; skipped?: string };
  reuse?: { hit: boolean; age_seconds?: number; reused_answer_id?: string; sources?: number; kept_as?: string };
  receipt?: AnswerReceipt;
  freshness?: {
    newest_visible_at: string | null;
    newest_source: string | null;
    newest_path: string | null;
    oldest_visible_at: string | null;
    documents: number;
    live?: number;
  } | null;
  entities?: { id: string; label: string; text: string }[];
  withheld?: number;
  verification?: Verification & { artifact_id?: string };
  workspace_scope?: { knowledge_bases: string[]; native?: string[]; compositions?: unknown[] };
  attachments?: AttachmentState[];
  confirmation?: AttachmentConfirmation;
  models?: { chat: string | null; decision: string | null };
  model_routing?: {
    mode: ModelRoutingPolicy["mode"];
    candidates: string[];
    selected: string | null;
    criteria: string;
    decision_model: string | null;
    outcome: "decided" | "single_available" | "fallback" | "not_needed";
    answer_shape?: {
      intent: string;
      intent_why: string;
      depth: "short" | "medium" | "long";
      depth_why: string;
      depth_decided_by: string;
      visual: string;
      visual_why: string;
      keywords: string[];
      question_words: number;
      history_turns: number;
      from_index: boolean;
    };
    reason?: string;
    confidence?: number | null;
    probabilities?: Record<string, number>;
  };
  question: string;
  answer: string;
  artifact?: ArtifactSummary | null;
  draft?: { id: string; title: string; form: string; status: string } | null;
  mode: "llm" | "extractive" | "inventory" | "search" | "remove";
  provider: string | null;
  model: string | null;
  credential_source: "session" | "environment" | null;
  error: string | null;
  citations: Citation[];
  facts: GraphFact[];
  focus_node_ids: string[];
  search_mode: string;
  counts: Record<string, number>;
  workflow?: string;
  steps?: WorkflowStep[];
  figures?: Figure[];
  route?: AnswerRoute;
  visual?: AnswerVisual | null;
  search_question?: string;
  decisions?: {
    mode: "beta" | "shadow";
    model: string;
    gates: string[];
    available: boolean;
    unavailable_reason?: string;
    accepted: boolean | null;
    repairs: number;
    draft_effort_used: string | null;
    calls: Record<string, unknown>[];
  };
  inventory?: {
    action: string;
    trigger: "rule" | "keyword";
    tool: string;
    filters: Record<string, unknown>;
    result: Record<string, unknown>;
    page?: InventoryPage;
  };
  keywords?: {
    used: string[];
    unknown: string | null;
    form: string | null;
    depth: string | null;
    visual: string | null;
    search: boolean;
  };
  inventory_hint?: string;
  scope?: AnswerScope;
  archive?: ArchiveResult;
  watch?: Watch | { status: "not watched"; reason: string };
  unwatch?: { status: string; unwatched: string[] };
}

export interface ArchivedDocument {
  source_name: string;
  path: string;
  name: string;
  id: string | null;
  disposition: "archived" | "removed" | "reinstated";
  reinstatable: boolean;
  archived_at?: string | null;
  archived_by?: string | null;
}

export interface ArchiveResult {
  knowledge_base: string;
  status: string;
  documents: ArchivedDocument[];
  documents_total?: number;
  sources: Record<string, { status: string; job_id?: string | null; queued_tasks?: string[] }>;
}

export interface ArchivedListing {
  knowledge_base: string;
  source_name: string | null;
  path_prefix: string | null;
  documents: ArchivedDocument[];
  total: number;
  page: { offset: number; limit: number; returned: number; has_more: boolean };
}

export interface AnswerScope {
  source_name: string | null;
  path_prefix: string | null;
  kind: "file" | "folder" | null;
  excluded: string[];
  unresolved: string[];
  notes: string[];
  keywords: string[];
  missing: string | null;
}

export interface HistoryTurn {
  question: string;
  answer: string;
  citations?: Citation[];
}

export type AnswerDepth = "short" | "medium" | "long";

export interface AnswerRoute {
  intent: string;
  depth: AnswerDepth;
  visual: "none" | "diagram" | "image";
  why?: Record<string, string>;
  decided_by?: Record<string, string>;
}

export interface Figure {
  figure: number;
  node_id: string;
  relative_path: string | null;
  caption: string;
  alt: string;
  cited_in: number[];
  shown: boolean;
}

export interface DiagramNode {
  id: string;
  label: string;
  cites: number[];
  inferred: boolean;
  group?: string;
}

export interface DiagramEdge {
  from: string;
  to: string;
  label: string;
  cites: number[];
  inferred: boolean;
}

export interface AnswerVisual {
  type: "diagram" | "images" | "image";
  status: "ok" | "declined" | "pending";
  reason?: string;
  note?: string;
  source?: "model" | "graph";
  diagram?: {
    kind: string;
    title: string;
    summary: string;
    viewpoint?: string;
    nodes: DiagramNode[];
    edges: DiagramEdge[];
  };
  mermaid?: string | null;
  markdown?: string;
  grounding?: { cited: number; inferred: number; ratio: number };
  figures?: Figure[];
  redraw?: { request: string; node_ids: string[]; knowledge_base: string | null; kinds: string[] };
}

export interface VisualResponse {
  request: string;
  visual: AnswerVisual | null;
  citations: Citation[];
  facts: GraphFact[];
  figures: Figure[];
}

export interface McpToolSummary {
  name: string;
  description: string;
}

export interface McpProfile {
  name: string;
  url: string | null;
  tools: number;
  description: string;
  stdio_args: string[];
}

export interface McpInfo {
  enabled: boolean;
  transports: Record<string, boolean>;
  mode?: "remote" | "local";
  server_name?: string;
  auth?: { oauth: boolean; api_token: boolean; personal_keys: boolean; provider?: string | null };
  streamable_http_url: string | null;
  stdio_command: string[];
  config_path: string;
  tools: McpToolSummary[];
  client_configs: Record<string, string>;
  profiles?: McpProfile[];
  knowledge_base_urls?: McpKnowledgeBaseUrls | null;
  stdio_scopes?: { this_knowledge_base: string[] | null; workspace: string[]; selection: string[] };
}

export interface McpKnowledgeBaseUrls {
  knowledge_base: string;
  this_knowledge_base: string;
  workspace: string;
  selection: string;
  profiles?: Record<string, { this_knowledge_base: string; workspace: string }>;
}

export interface LoadStage {
  state: "ready" | "loading" | "waiting" | "paused" | "off";
  percent: number | null;
  documents?: number | null;
  of?: number | null;
  left?: number;
  remaining_seconds?: { low: number; high: number } | null;
  slow?: boolean;
}

export interface LoadCoverage {
  words: LoadStage;
  meaning: LoadStage;
  links: LoadStage;
}

export interface LoadWait {
  reason: string;
  source: string | null;
  detail: string;
  cause?: string;
  fix?: string;
}

export interface LoadingSource {
  source: string;
  coverage: LoadCoverage;
  waiting_for: LoadWait | null;
}

export interface LoadReceipt {
  documents: number;
  passages: number;
  left_out: number;
  left_out_sample: { path?: string | null; error?: string | null }[];
  words_seconds: number | null;
  meaning_seconds: number | null;
  cost_at_most: number | null;
}

export interface CheckedAddress {
  address: string;
  readable: boolean;
  unchecked?: boolean;
  reason: string | null;
  message: string | null;
  fix: "sign_in" | "edit" | "retry" | null;
  name?: string | null;
  type?: string | null;
  files: number | null;
  media?: VideoOffer;
  estimate: {
    passages: number;
    words_seconds: { low: number; high: number };
    meaning_seconds: { low: number; high: number } | null;
    cost: { meaning: number | null };
  } | null;
}

export interface QuickAddResponse {
  refused?: CheckedAddress[];
  status: string;
  sources: { name: string; type: string; path: string; description?: string }[];
  sync_results: SyncResult[];
  syncing: string[];
  visibility?: VisibilityToken[];
}

export interface TaxonomyNode {
  line: number;
  level: number;
  number?: string | null;
  title: string;
  kind: string;
  path: string;
  children: TaxonomyNode[];
}

export interface TaxonomyIssue {
  kind: "gap" | "duplicate" | "out_of_order";
  series: string;
  parent: string;
  after?: string | null;
  at?: string | null;
  line: number;
  missing?: number[];
  missing_count?: number;
}

export interface TaxonomyDocument {
  relative_path: string;
  heading_count: number;
  tree: TaxonomyNode[];
  issues: TaxonomyIssue[];
}

export interface TaxonomyResponse {
  documents: TaxonomyDocument[];
  heading_count: number;
  issue_count: number;
  truncated: boolean;
}

export interface JobProgress {
  phase: string;
  current: number;
  total: number | null;
  detail: string;
  fraction: number | null;
}

export interface SourceProgress {
  source: string;
  phase: string;
  current: number;
  total: number | null;
  detail: string;
  status: string;
  active: boolean;
  fraction: number | null;
  indexed: number;
  skipped: number;
  failed: number;
  bytes_done: number;
  files_per_second: number | null;
  eta_seconds: number | null;
  seconds_since_progress: number;
  stalled: boolean;
  started_at: string;
  last_progress_at: string;
  finished_at: string | null;
  phase_seconds: Record<string, number>;
  failures: { path: string; error: string }[];
}

export interface JobRecord {
  id: string;
  kind: string;
  label: string;
  targets: string[];
  status: "queued" | "running" | "succeeded" | "failed" | "cancelled";
  progress: JobProgress;
  started_at: string;
  finished_at: string | null;
  error: string | null;
  result: Record<string, unknown> | null;
  log: string[];
  active: boolean;
  sources: SourceProgress[];
  stalled: boolean;
  failed_files: number;
}

export interface UploadResponse {
  status: string;
  source_name: string;
  path: string;
  stored: { filename: string; path: string; size_bytes: number }[];
  rejected: { filename: string; error: string }[];
  syncing: boolean;
  job_id: string | null;
  visibility?: VisibilityToken | null;
}

export interface UploadAccepted extends Omit<JobRecord, "status"> {
  status: "accepted";
  job_id: string;
  source_name: string;
  files: string[];
  reused: "running" | null;
}

export interface ExportJobStart extends JobRecord {
  job_id: string;
  reused: "running" | "ready" | null;
}

export interface ExportJobResult {
  key: string;
  source: string;
  format: string;
  path_prefix: string | null;
  documents: number;
  total: number;
  files: { part: number; filename: string; bytes: number; documents: number; media_type: string }[];
  download: string;
}

export interface MountRemedy {
  host_path: string;
  container_path: string;
  compose_volume: string;
  docker_run_flag: string;
  config_patch: Record<string, unknown>;
  cli: string;
}

export interface HostPathReport {
  status: "native" | "visible" | "not_mounted" | "unknown";
  host_path: string;
  container_path: string | null;
  exists: boolean;
  remedy: MountRemedy | null;
  in_container: boolean;
  allowed: boolean;
  policy_error?: string;
}

export interface RetrievalSettings {
  max_rounds: number | null;
  per_query_results: number | null;
  max_context_passages: number | null;
  retrieval_modes: string[] | null;
  expand_graph: boolean | null;
  expand_depth: number | null;
  expand_per_node: number | null;
  grade_evidence: boolean | null;
  grader_model: string | null;
  verify_citations: boolean | null;
  max_facts: number | null;
}

export interface RetrievalResponse {
  retrieval: RetrievalSettings;
  effective: Record<string, unknown>;
  workflow_options: Record<string, unknown>;
  defaults: Record<string, unknown>;
  field_help: Record<string, string>;
}

export interface ConfigSection {
  id: string;
  values: Record<string, unknown>;
  live_applicable: boolean;
}

export interface ConfigSectionResult {
  status: string;
  section: string;
  applied: boolean;
  restart_required: boolean;
  wrote_config: boolean;
  values: Record<string, unknown>;
}

export interface KnowledgeBaseInfo {
  id: string;
  name: string;
  description: string;
  environment: string;
  version: string;
  state_path: string;
  config_path: string;
}

export interface KnowledgeBaseUpdate extends KnowledgeBaseInfo {
  status: string;
  changed: string[];
  wrote_config: boolean;
  restart_required: boolean;
  rename: {
    previous: string;
    current: string;
    reindex_required: boolean;
    detail: string;
  } | null;
}

export interface GraphHub {
  node_id: string;
  degree: number;
  label: string | null;
  type: string | null;
}

export interface GraphDiagnostics {
  total_nodes: number;
  total_links: number;
  node_types: Record<string, number>;
  edge_types: Record<string, number>;
  orphan_count: number;
  orphan_sample: string[];
  density: number;
  hubs: GraphHub[];
}

export interface GraphPath {
  source: string;
  target: string;
  found: boolean;
  hops: number | null;
  path: (GraphNode & { node_id: string })[];
}

export type EvaluationMetricStatus =
  | "pass"
  | "warn"
  | "fail"
  | "informational"
  | "insufficient_evidence"
  | "not_applicable";

export type EvaluationClassification =
  | "demonstrated"
  | "structural"
  | "diagnostic"
  | "operational";

export interface EvaluationStatus {
  status:
    | "running"
    | "completed"
    | "truncated"
    | "invalid"
    | "failed"
    | "interrupted"
    | "none"
    | "unknown";
  run_id?: string;
  snapshot_id?: string;
  mode?: string;
  phase?: string | null;
  phase_detail?: string | null;
  completed_units?: number;
  total_units?: number;
  fraction?: number | null;
  started_at?: string;
  finished_at?: string | null;
  heartbeat_at?: string | null;
  owner?: string | null;
  attempts?: number;
  error?: string | null;
  gates_passed?: boolean;
  active?: boolean;
  detail?: string;
  enabled?: boolean;
  promotion_enabled?: boolean;
  auto_trigger?: boolean;
  knowledge_base?: string;
  state?: RetrievalQualityState;
  reason?: string;
  next_step?: string;
  questions?: number;
  needed?: number;
  request?: {
    requested_at?: string;
    requested_by?: string | null;
    mode?: string;
    attempts?: number;
    last_error?: string | null;
  } | null;
}

export type RetrievalQualityState =
  | "off"
  | "collecting"
  | "due"
  | "queued"
  | "running"
  | "interrupted"
  | "ready"
  | "failed";

export interface EvaluationHealthEntry {
  metric_id?: string;
  value: number | null;
  status: EvaluationMetricStatus;
  numerator?: number | null;
  denominator?: number | null;
  classification?: EvaluationClassification;
}

export interface EvaluationGate {
  gate_id: string;
  passed: boolean;
  observed: number;
  maximum: number;
  detail: string;
  evidence: Record<string, unknown>;
}

export interface EvaluationMetricResult {
  metric_id: string;
  metric_version: number;
  classification: EvaluationClassification;
  optional: boolean;
  scope: {
    snapshot_id: string;
    cohort_id: string | null;
    variant_id: string | null;
    query_id: string | null;
  };
  result: {
    value: number | null;
    numerator: number | null;
    denominator: number | null;
    unit: string;
    status: EvaluationMetricStatus;
    threshold: number | null;
  };
  calculation: {
    formula: string;
    substituted: string;
    operands: Record<string, unknown>;
  };
  evidence: {
    proof_ids: string[];
    interaction_ids: string[];
    artifact_ids: string[];
    excluded_count: number;
    exclusion_reasons: Record<string, number>;
  };
  interpretation: {
    summary: string;
    supports_claim: string;
    does_not_support: string;
  };
}

export interface EvaluationCandidateDecision {
  candidate_id: string;
  rule_id: string;
  kind: string;
  decision: string;
  reasons: string[];
  evidence: Record<string, unknown>;
  applied?: boolean;
  note?: string;
  error?: string;
}

export interface EvaluationReport {
  schema_version: number;
  run_identity: Record<string, unknown> & {
    run_id: string;
    snapshot_id: string;
    mode: string;
    primary_variant: string;
    baseline_variant: string;
    attempts?: number;
    resumed_replays?: number;
  };
  snapshot_integrity: {
    complete: boolean;
    incomplete_sections: string[];
    manifest: Record<string, unknown>;
  };
  evidence_coverage: {
    sufficient: boolean;
    eligible_queries: number;
    evidenced_queries: number;
    independent_interactions: number;
    max_single_query_share: number;
    reasons: string[];
  };
  health_vector: Record<string, EvaluationHealthEntry>;
  classification_breakdown: Record<string, string[]>;
  baseline_comparison: EvaluationMetricResult[];
  memory_attribution: EvaluationMetricResult[];
  generalization: {
    learned: EvaluationMetricResult | null;
    temporal_holdout: EvaluationMetricResult | null;
    gap: EvaluationMetricResult | null;
    note: string;
  };
  controls_and_regressions: EvaluationMetricResult | null;
  gates: EvaluationGate[];
  optional_diagnostics: Record<string, unknown>;
  candidate_decisions: EvaluationCandidateDecision[];
  composite: Record<string, unknown>;
  limitations: {
    unjudged_share: number | null;
    failed_queries: Record<string, Record<string, string>>;
    truncated_replays: Record<string, number>;
    metrics_withheld: { metric_id: string; problems: string[] }[];
  };
  longitudinal: {
    previous_snapshot_id: string | null;
    snapshot_diff: string[];
    material_change: string[];
  };
  explanations: {
    end_user: string;
    agent: Record<string, unknown>;
    developer: Record<string, unknown>;
  };
}

export interface EvaluationRunSummary {
  run_id: string;
  snapshot_id: string;
  started_at: string;
  finished_at: string | null;
  status: string;
  mode: string;
  gates_passed: number | boolean;
}

export interface EvaluationCohortSummary {
  cohort_id: string;
  name: string;
  purpose: string;
  query_count: number;
  frozen: boolean;
  created_at: string;
  window_start: string | null;
  window_end: string | null;
}

export interface EvaluationTrendPoint {
  started_at: string;
  snapshot_id: string;
  run_id: string;
  value: number | null;
  numerator: number | null;
  denominator: number | null;
  status: EvaluationMetricStatus;
  variant_id: string | null;
  cohort_id: string | null;
}

export interface EvaluationTaxonomyEvent {
  event_type: string;
  polarity: "positive" | "negative" | "unknown";
  strength: "weak" | "moderate" | "strong" | "conclusive";
  note: string;
}

export interface TuningStageEntry {
  stage: string;
  count: number;
}

export interface TuningHistogram {
  counts: Record<string, number>;
  evaluated: number;
  served: number;
  misses: number;
  actionable_misses: number;
  actionable_share: number | null;
  dominant_stage: string | null;
  ranked: TuningStageEntry[];
}

export interface TuningDiagnosis {
  diagnosis_id: string;
  cohort_name: string;
  histogram: TuningHistogram;
  unevidenced_queries: number;
  summary: string;
}

export interface TuningPoint {
  point_id: string;
  values: Record<string, number>;
  delta: Record<string, [number, number]>;
  delta_description: string;
}

export interface TuningProposal {
  point: TuningPoint;
  motivating_stage: string;
  rationale: string;
  cost_class: string;
  strategy: string;
  generation: number;
}

export interface TuningTrial {
  trial_id: string;
  proposal: TuningProposal;
  cohort_name: string;
  metrics: Record<string, number>;
  histogram: TuningHistogram;
  evaluated_queries: number;
  excluded_queries: number;
  searches: number;
  duration_ms: number;
  failed: string;
}

export interface TuningComparison {
  metric: string;
  baseline_value: number;
  treatment_value: number;
  delta: number;
  paired_queries: number;
  improved_queries: number;
  regressed_queries: number;
  excluded_queries: number;
  formula: string;
  substituted: string;
}

export interface TuningGate {
  gate_id: string;
  passed: boolean;
  blocking: boolean;
  summary: string;
  observed: unknown;
  threshold: unknown;
}

export interface TuningDecision {
  decision_id: string;
  outcome: "promote" | "reject" | "no_change" | "insufficient_evidence";
  reason: string;
  winning_point_id: string;
  comparisons: TuningComparison[];
  gates: TuningGate[];
  gates_passed: boolean;
  holdout_confirmed: boolean;
  control_regressed: boolean;
}

export interface TuningBundle {
  bundle_id: string;
  kb_id: string;
  experiment_id: string;
  decision_id: string;
  parameters: Record<string, number>;
  replaces: Record<string, number>;
  metrics: Record<string, number>;
  gates: TuningGate[];
  motivating_stage: string;
  rationale: string;
  created_at: string;
  applied_at?: string;
  applied_by?: string;
  superseded_at?: string;
  active?: boolean;
}

export interface TuningReport {
  experiment: { experiment_id: string; snapshot_id: string; cohort_id: string };
  objective?: TuningObjective & {
    baseline_score?: number | null;
    baseline_substituted?: string;
  };
  mechanisms?: Record<string, TuningMechanism>;
  diagnosis: TuningDiagnosis;
  decision: TuningDecision;
  bundle: TuningBundle | null;
  baseline: TuningTrial;
  trials: TuningTrial[];
  trial_count: number;
  searches: number;
  primary_metric: string;
}

export interface TuningStatus {
  experiment_id: string;
  status: string;
  phase: string;
  phase_detail: string;
  completed_units: number;
  total_units: number;
  progress: number | null;
  searches: number;
  attempts: number;
  error: string;
  enabled?: boolean;
  auto_enabled?: boolean;
  auto_apply?: boolean;
  tracking_backend?: string;
}

export interface TuningExperimentSummary {
  experiment_id: string;
  status: string;
  phase: string;
  started_at: string;
  finished_at: string;
  searches: number;
  progress: number | null;
}

export interface TuningParameterSpec {
  name: string;
  stage: string;
  cost_class: string;
  candidates: number[];
  bounds: number[];
  rationale: string;
}

export interface TuningParameters {
  active: {
    provenance: string;
    bundle_id: string;
    values: Record<string, number>;
    bundle: TuningBundle | null;
    base: { values: Record<string, number>; source: string; explanation: string };
    overlay: {
      values: Record<string, number>;
      bundle_id: string;
      applied_at: string;
      applied_by: string;
      explanation: string;
    };
    changes: { parameter: string; stage: string; base: number; active: number }[];
  };
  objective?: TuningObjective;
  explanations?: Record<string, GlossaryEntry>;
  space: {
    digest: string;
    pinned: string[];
    parameters: TuningParameterSpec[];
    cost_classes: Record<string, string[]>;
  };
  config_fragment: { search: { ranking: Record<string, number> } };
}

export interface TuningSweepPoint {
  trial_id: string;
  value: number | null;
  baseline_value: number | null;
  metric: number | null;
  stage: string;
  cost_class: string;
}

export interface TuningTrialRow {
  trial_id: string;
  point_id: string;
  cohort_name: string;
  cost_class: string;
  motivating_stage: string;
  generation: number;
  metrics: Record<string, number>;
  point: { delta_description?: string; values?: Record<string, number> };
  proposal: { rationale?: string };
  evaluated_queries: number;
  searches: number;
}

export interface TuningTrials {
  experiment_id: string;
  primary_metric: string;
  trials: TuningTrialRow[];
  sweeps: Record<string, TuningSweepPoint[]>;
}

export interface TuningHealth {
  status: "measured" | "insufficient_evidence";
  classification?: string;
  samples: number;
  minimum_samples?: number;
  reason?: string;
  sample_rate?: number;
  observation_enabled?: boolean;
  empty?: {
    count: number;
    rate: number;
    by_stage: Record<string, { count: number; share: number | null }>;
  };
  arms?: Record<
    string,
    {
      observed: number;
      contributed: number;
      contribution_rate: number | null;
      failed: number;
    }
  >;
  filters?: Record<string, { dropped: number; per_search: number }>;
  truncation?: { count: number; rate: number };
  results_per_search?: number;
  bundles?: Record<string, number>;
  mixed_configurations?: boolean;
  does_not_support?: string;
  explanations?: Record<string, GlossaryEntry>;
}

export interface GlossaryEntry {
  term: string;
  label: string;
  kind: string;
  means: string;
  impact: string;
  does_not_mean: string;
  direction: "higher" | "lower" | "neutral";
  stage?: string;
  cost_class?: string;
  bounds?: number[];
}

export interface TuningGlossary {
  metrics: GlossaryEntry[];
  health: GlossaryEntry[];
  stages: GlossaryEntry[];
  gates: GlossaryEntry[];
  parameters: GlossaryEntry[];
  parameters_without_explanation: string[];
  reading_notes: string[];
}

export interface TuningObjective {
  objective_id: string;
  label: string;
  weights: Record<string, number>;
  primary_metric: string;
  summary: string;
  trades_away: string;
  higher_is_better: boolean;
}

export interface TuningObjectives {
  active: TuningObjective;
  available: TuningObjective[];
  configured_by: string;
}

export interface TuningLineageEntry {
  bundle_id: string;
  experiment_id: string;
  decision_id: string;
  created_at: string;
  applied_at: string;
  applied_by: string;
  superseded_at: string;
  active: boolean;
  parameters: Record<string, number>;
  replaced: Record<string, number>;
}

export interface TuningLineage {
  lineage: TuningLineageEntry[];
  base_explanation: string;
}

export interface TuningMechanism {
  metrics: Record<string, number>;
  objective_score: number | null;
  evaluated_queries: number;
  hybrid_gain?: number;
  provider?: string;
  semantic?: boolean;
}

export interface ReadyStatus {
  status: "ready" | "not_ready" | "draining" | "standby";
  reason?: string;
  role?: string;
  indexes_locally?: boolean;
  drains_queue?: boolean;
  leader?: boolean;
  draining_for_seconds?: number;
  graph_generation?: { loaded?: string | null; published?: string | null; source?: string };
}

export interface RegionComponent {
  name: string;
  label: string;
  state: "ready" | "warming" | "waking" | "unavailable";
  detail: string;
  up_seconds?: number;
}

export interface RegionStatus {
  status: "ready" | "warming" | "waking" | "unavailable";
  components: RegionComponent[];
  elapsed_seconds: number;
  typical_seconds: number;
  message: string;
  served_by: "api" | "wake_gate";
  health?: "healthy" | "tidying" | "needs_you";
  health_label?: string;
  health_message?: string;
  pressure?: { kind: "disk" | "memory"; level: string; message: string } | null;
  needs?: HealthNeed[];
  memory?: HealthMemory;
  memory_limits?: MemoryLimits | null;
  disks?: HealthDisk[];
  storage?: { kind: string; label: string; bytes: number; count: number | null; next_leaves_at?: string }[];
  stuck?: { count: number; oldest_at: string | null };
  measured_at?: string | null;
  repairs?: { kind: string; label: string; count: number; last_at: string | null; detail?: string }[];
}

export interface HealthNeed {
  id: string;
  kind: "service" | "disk" | "memory_limits" | "repair" | "upkeep";
  title: string;
  detail: string;
  repairs?: string[];
}

export interface HealthMemory {
  used_bytes?: number | null;
  limit_bytes?: number | null;
  machine_bytes?: number;
  machine_used_bytes?: number;
  easing: number;
  easing_detail?: string | null;
}

export interface MemoryLimits {
  limits_bytes: number;
  machine_bytes: number;
  percent: number;
  too_high: boolean;
  settings: Record<string, string> | null;
  too_small?: string;
}

export interface HealthDisk {
  kind: string;
  label: string;
  total_bytes: number;
  free_bytes: number;
  percent: number;
  level: "ok" | "tidy" | "pause" | "refuse";
  days_to_tidy_level?: number | null;
}

export interface UpkeepHeldItem {
  id: string;
  rule: string;
  label: string;
  bytes: number;
  reason: string;
  state: string;
  remove_after: string | null;
  knowledge_base: string | null;
}

export interface Upkeep {
  enabled: boolean;
  preview_until: string | null;
  rules: { id: string; label: string; when: string; action: string }[];
  kept: { owner: string; kind: string; rule: string; stores: number }[];
  held: UpkeepHeldItem[];
  held_bytes: number;
  restored: UpkeepHeldItem[];
  receipts: { id: string; at: string; actor: string; action: string; rule?: string; label?: string; count?: number; bytes?: number; reason?: string }[];
  can_apply: boolean;
}

export interface UpkeepPreview {
  id: string;
  message: string;
  goes_now: { id: string; label: string; reason: string; count: number; bytes: number }[];
  to_hold: UpkeepHeldItem[];
  frees_now_bytes: number;
  holds_bytes: number;
  hold_days: number;
  your_call: { knowledge_base: string; bytes: number; documents: number }[];
  problems: { id: string; label: string }[];
}

export interface UpkeepRun {
  applied: boolean;
  changed?: boolean;
  freed_bytes?: number;
  held?: number;
  held_bytes?: number;
}

export type QueueTaskState =
  | "awaiting_claim"
  | "retry_scheduled"
  | "claimed"
  | "claim_lapsed"
  | "dead";

export interface QueueTask {
  task_id: string;
  request_id?: string | null;
  source: string;
  mode: string;
  state: QueueTaskState;
  enqueued_at: string | null;
  visible_at: string | null;
  waiting_seconds: number | null;
  claimed_by: string | null;
  attempts: number;
  max_attempts: number;
  last_error: string | null;
  position: number | null;
}

export interface StageTiming {
  label: string;
  count: number;
  p50: number | null;
  p95: number | null;
  p99: number | null;
}

export interface IndexingTimings {
  knowledge_base: string;
  window_hours: number;
  since: string;
  documents: number;
  last_visible_at: string | null;
  stage_order: string[];
  stages: Record<string, StageTiming>;
  sources: { source: string; documents: number; last_visible_at: string | null; stages: Record<string, StageTiming> }[];
  recent: {
    source_id: string;
    relative_path: string;
    priority: string | null;
    mode: string | null;
    committed_at: string;
    visible_at: string | null;
    queue_ms: number | null;
    lane_wait_ms: number | null;
    prepare_ms: number | null;
    commit_ms: number | null;
    visible_ms: number | null;
    total_ms: number | null;
  }[];
  note: string;
}

export interface IndexQueueStatus {
  knowledge_base: string;
  enabled: boolean;
  backend: string | null;
  listing: "complete" | "ledger" | "unavailable" | "not_applicable";
  depth: Record<string, number> | null;
  tasks: QueueTask[];
  counts: Record<QueueTaskState, number>;
}

export interface CancelSyncResult {
  knowledge_base: string;
  source_name: string;
  status: "cancel_requested";
  stage: "running" | "queued";
  first_request: boolean;
  requested_by: string | null;
  requested_at: string | null;
  reason: string | null;
  run: { run_id: string; owner: string; started_at: string } | null;
  queued: {
    request_id: string;
    task_id: string;
    mode: string;
    requested_at: string;
    state: "cancelled" | "claimed";
  }[];
}

export type DocumentViewer =
  | "markdown"
  | "code"
  | "json"
  | "yaml"
  | "table"
  | "notebook"
  | "html"
  | "svg"
  | "pdf"
  | "spreadsheet"
  | "slides"
  | "document"
  | "image"
  | "audio"
  | "video"
  | "text";

export interface BrowseCrumb {
  name: string;
  source: string;
  path: string;
}

export interface QualityFlag {
  code: string;
  severity: "warning" | "error";
  reason: string;
}

export interface FileQuality {
  status: "ok" | "warning" | "error";
  flags: QualityFlag[];
}

export interface FolderHealth {
  percent: number | null;
  status: string;
  ok?: number;
  warning?: number;
  error?: number;
}

export interface BrowseFolder {
  name: string;
  path: string;
  documents: number;
  health?: FolderHealth | null;
  source?: string;
  source_type?: string | null;
}

export interface BrowseFile {
  id: string | null;
  name: string;
  path: string;
  type: string | null;
  extension: string;
  size_bytes?: number | null;
  last_indexed_at?: string | null;
  viewer: DocumentViewer | null;
  language?: string | null;
  url?: string | null;
  quality?: FileQuality;
}

export interface BrowseResponse {
  knowledge_base: string;
  source: string | null;
  path: string;
  parent: string | null;
  breadcrumbs: BrowseCrumb[];
  health?: FolderHealth | null;
  directories: BrowseFolder[];
  files: BrowseFile[];
  totals: { directories: number; files: number; documents: number };
  page: { offset: number; limit: number; returned: number; has_more: boolean };
}

export interface DocumentOutlineEntry {
  title: string;
  path: string;
  level: number;
  line?: number | null;
}

export interface DocumentContent {
  knowledge_base: string;
  document: {
    id: string;
    source: string;
    path: string;
    name: string;
    type: string;
    extension: string;
    size_bytes?: number | null;
    last_indexed_at?: string | null;
    sha256?: string | null;
    mime_type?: string | null;
    version?: PastVersionMark;
  };
  as_of?: AsOf;
  breadcrumbs: BrowseCrumb[];
  viewer: DocumentViewer;
  language: string | null;
  content: string | null;
  content_origin: "file" | "extracted" | "chunks" | "masked" | null;
  truncated: boolean;
  outline: DocumentOutlineEntry[];
  focus: {
    chunk_id: string;
    chunk_index?: number;
    start_line?: number | null;
    end_line?: number | null;
    heading_path?: string | null;
    excerpt?: string;
  } | null;
  raw: { available: boolean; mime_type: string | null };
  page?: { url: string; available: boolean } | null;
  media?: { kind?: string; read?: boolean; play?: string; reading?: { state: string; reason: string | null } };
}

export type PipelineState = "scheduled" | "paused" | "manual" | "deleted";

export interface PipelineRun {
  id: string;
  status: string;
  mode?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  duration_seconds?: number | null;
  fetched?: number | null;
  indexed?: number | null;
  unchanged?: number | null;
  removed?: number | null;
  unreadable: number;
  error?: string | null;
  trace_id?: string | null;
}

export interface PipelineSettings {
  schedule: "auto" | "manual";
  paused: boolean;
  pipeline: boolean;
  interval_seconds: number | null;
  max_refresh_seconds: number | null;
  max_items_per_run: number | null;
  min_request_interval_seconds: number | null;
  respect_robots: boolean;
  on_startup: boolean;
  on_file_change: string | boolean;
  on_git_commit: boolean;
  min_interval_seconds: number | null;
  yield_to_content: boolean;
  fetch?: "direct" | "rendered";
}

export interface IngestFix {
  action: "retry_now" | "retry_tonight" | "use_rendered" | "upload_as_files";
  label: string;
}

export interface IngestMonitor {
  knowledge_base: string;
  indexers: {
    members: { owner: string; heartbeat_at: string | null; partitions: number; live: boolean }[];
    active: number;
    standby: number;
    partitions: { total: number; owned: number };
  };
  links: { pending: number; oldest_seconds: number | null };
  renderer: boolean;
  sources: {
    source: string;
    type: string | null;
    lane: { partition: number; owner: string | null; reserved: boolean };
    freshness: {
      committed_at: string | null;
      seconds: number | null;
      seq: number | null;
      target: { kind: "pushed" | "connector" | "scheduled"; seconds: number | null; label: string };
      measured: { p50_seconds: number | null; p95_seconds: number | null; documents: number } | null;
      detection?: {
        mode: string;
        schedule: string;
        last_provider_check_at: string | null;
        coverage: { checked: number; listed: number | null } | null;
      };
    };
    links: { catching_up: boolean };
    unreadable: {
      total: number;
      items: { path: string; error: string | null; reason: "unreadable" | "script_shell"; fixes: IngestFix[] }[];
    };
  }[];
}

export interface EntityCard {
  wiki?: { slug: string; title: string };
  knowledge_base: string;
  entity: {
    id: string;
    label: string;
    type?: string;
    related?: { id: string; label: string; documents: number }[];
    aliases: { items: string[]; total: number };
    mentions: number;
    sources: { source: string; documents: number }[];
    catching_up: string[];
  };
  documents: { items: { id: string; source: string; path: string }[]; total: number };
}

export interface PipelineDefaults {
  default_source_interval_seconds: number | null;
  configured_seconds: number | null;
  beat_seconds: number;
  choices: number[];
}

export interface PipelineRow {
  name: string;
  type: string;
  description?: string | null;
  state: PipelineState;
  documents?: number | null;
  schedule: {
    mode: string;
    label: string;
    min_interval_seconds?: number;
    max_interval_seconds?: number;
    beat_seconds?: number;
    interval_seconds?: number;
    interval_from?: "source" | "region default" | "every beat";
  };
  settings: Partial<PipelineSettings>;
  last_run: PipelineRun | null;
  running: { since?: string | null; heartbeat_at?: string | null; phase?: string | null; progress?: { current?: number; total?: number } | null } | null;
  queued: { task_id: string; state: string; waiting_seconds?: number | null }[];
  next_run: { label: string; at: string | null } | null;
  due_next_hour: number | null;
  health: { percent: number | null; status: string; readable: number; unreadable: number } | null;
  quality: { ok: number; warning: number; error: number; by_code: Record<string, number> } | null;
  pacing: { label: string; source?: string; delay_seconds?: number; hosts?: Record<string, number>; budget_deferred?: number | null };
}

export interface PipelineList {
  knowledge_base: string;
  pipelines: PipelineRow[];
  totals: Record<string, number>;
  beat_seconds: number;
  defaults?: PipelineDefaults;
}

export interface PipelineDetail extends PipelineRow {
  stages: { phase: string; seconds: number }[];
  runs: PipelineRun[];
  failures: { cause: string; documents: number; examples: string[] }[];
  next_due: { url: string; at: string | null }[];
}

export interface LedgerDocument {
  id: string | null;
  path: string;
  url: string | null;
  status: "ok" | "warning" | "error";
  flags: { code: string; severity: string; reason: string }[];
  last_read_at: string | null;
  last_changed_at: string | null;
  next_check_at: string | null;
  next_check: string | null;
  interval_seconds: number | null;
  server_said: string | null;
  validator: string | null;
}

export interface LedgerPage {
  source_name: string;
  state: string;
  documents: LedgerDocument[];
  totals: Record<string, number>;
  pagination: { limit: number; offset: number; returned: number; next_offset: number | null };
}

export interface LedgerDetail {
  source_name: string;
  document: LedgerDocument;
  failed_runs: { at: string | null; error: string | null }[];
}

export interface ConnectionField {
  name: string;
  label: string;
  secret: boolean;
  required: boolean;
  placeholder: string;
  help: string;
  kind: "text" | "textarea" | "url";
}

export interface ConnectionMethod {
  id: string;
  label: string;
  browser: boolean;
  fields: ConnectionField[];
  oauth: {
    service: string;
    client_id_env: string;
    client_secret_env: string;
    register_url: string;
    secret_required: boolean;
    scopes: string[];
    client_configured?: boolean;
    callback_path?: string;
  } | null;
}

export interface ConnectionProvider {
  id: string;
  label: string;
  kind: "source" | "model";
  description: string;
  env: string | null;
  hosts: string[];
  source_types: string[];
  token_url: string | null;
  checkable: boolean;
  methods: ConnectionMethod[];
}

export interface ConnectionCheck {
  ok: boolean;
  detail: string;
  account: string | null;
  checked_at: string;
}

export interface ConnectionRecord {
  name: string;
  provider: string;
  label: string;
  kind: "source" | "model" | null;
  method: string;
  status: string;
  details: { account?: string; hint?: string; method_label?: string; [key: string]: unknown };
  created_at: string;
  updated_at: string;
  created_by: string | null;
  check: ConnectionCheck | null;
  stands_in_for: string | null;
  overridden_by_environment: boolean;
  used_by: string[];
}

export interface ConnectionsResponse {
  connections: ConnectionRecord[];
  providers: ConnectionProvider[];
  vault: { available: boolean; key_source: string | null; reason: string | null };
}

export type GapStatus = "open" | "assigned" | "fix_applied" | "closed" | "rejected";
export type GapCause = "pending" | "missing" | "not_visible" | "unreadable" | "vocabulary" | "weak_answer";

export interface KnowledgeGap {
  id: string;
  question: string;
  status: GapStatus;
  cause: GapCause;
  owner: string | null;
  demand: {
    asks: number;
    sessions: number;
    surfaces: Record<string, number>;
    signals: Record<string, number>;
    last_asked: string | null;
  };
  first_seen: string;
  last_seen: string;
  resolution: Record<string, unknown> | null;
  recheck_count: number;
  last_rechecked_at: string | null;
}

export interface KnowledgeGapList {
  knowledge_base: string;
  enabled: boolean;
  reason: string | null;
  window_days: number;
  total?: number;
  counts?: Record<GapStatus, number>;
  open_causes?: Record<string, number>;
  gaps?: KnowledgeGap[];
  next_offset?: number | null;
}

export interface KnowledgeGapDetail extends KnowledgeGap {
  cause_detail: Record<string, unknown>;
  asks: { question: string; signal: string; modality: string | null; asked_at: string; principal?: string }[];
  history: { at: string; action: string; actor: string | null; detail: Record<string, unknown> }[];
  actions: string[];
}

export interface Watch {
  id: string;
  artifact_id: string;
  kind: string;
  title: string;
  question: string | null;
  owner: string | null;
  state: "active" | "paused";
  pause_reason: string | null;
  version: number;
  last_seen_version: number;
  unread: number;
  rechecked: boolean;
  sources: string[];
  checked_at: string | null;
  changed_at: string | null;
  watchers: number;
  watching_since: string | null;
  archived: boolean;
  latest?: { answer?: string; citations?: unknown[] };
  created_question?: boolean;
  already_watching?: boolean;
  verification?: Verification | null;
}

export interface Verification {
  by: string;
  at: string;
  until: string | null;
  state: "verified" | "needs_recheck" | "expired";
  version: number;
  lapsed_at: string | null;
  reason: string | null;
}

export interface AuditEvent {
  id: string;
  created_at: string;
  actor: string | null;
  via: string | null;
  action: string;
  entity_type: string;
  entity_id: string | null;
  knowledge_base: string | null;
  details: Record<string, unknown>;
}

export interface AuditPage {
  events: AuditEvent[];
  count: number;
  next: string | null;
  filters: Record<string, string>;
}

export interface AuditFilters {
  actor?: string;
  action?: string;
  action_prefix?: string;
  entity_type?: string;
  knowledge_base?: string;
  via?: string;
  since?: string;
  until?: string;
}

export interface KnowledgeBaseMember {
  member: string;
  display_name: string;
  added_by: string | null;
  added_at: string | null;
  knowledge_base: string;
  owner: boolean;
  kind?: "person" | "group";
}

export interface WatchList {
  watches: Watch[];
  unread: number;
  unread_notices: number;
  enabled: boolean;
}

export interface WatchDocumentChange {
  source?: string;
  path?: string;
  document?: string;
}

export interface WatchChange {
  id: string;
  version: number;
  trigger: string;
  created_at: string;
  unread: boolean;
  before?: string;
  after?: string;
  documents?: { added?: WatchDocumentChange[]; modified?: WatchDocumentChange[]; removed?: WatchDocumentChange[] };
  citations?: unknown[];
}

export interface WatchChanges {
  watch: string;
  title: string;
  question: string | null;
  version: number;
  changes: WatchChange[];
}

export interface WatchNotice {
  id: string;
  artifact_id: string;
  question: string | null;
  title: string;
  reason: string;
  label: string;
  actor: string | null;
  batch_id: string | null;
  last_answer: string | null;
  restorable: boolean;
  created_at: string;
  read: boolean;
}

export interface SettingScopes {
  knowledge_base: string;
  configured: string;
  sections: {
    section: string;
    label: string;
    scope: "workspace" | "knowledge_base";
    per_knowledge_base: string[];
    where: string;
    overrides: string[];
  }[];
}

export type GuardAction = "mask" | "hold" | "block" | "allow";
export interface GuardPolicy {
  enabled: boolean;
  actions: Record<string, GuardAction>;
  custom_patterns: { name: string; pattern: string }[];
  business_contact_exception: boolean;
  disabled: string[];
  categories: Record<string, { action: GuardAction; detectors: string[]; can_allow: boolean }>;
  actions_available: GuardAction[];
  detectors: { name: string; category: string; severity: string; enabled: boolean }[];
  exception: {
    name: string;
    enabled: boolean;
    applies_to: string;
    allows: string[];
    keeps: string;
    never_allows: string[];
  };
  changed: string[];
  documents: Record<string, number>;
  [key: string]: unknown;
}

export interface GuardFinding {
  detector: string;
  category: string;
  severity: string;
  action: string;
  exception: string | null;
  line: number | null;
  occurrences: number;
  value_hash: string;
}

export interface GuardDocument {
  source: string;
  relative_path: string;
  artifact_id: string | null;
  outcome: string;
  status: string;
  severity: string;
  last_seen_at: string | null;
  meaning: string;
  findings: GuardFinding[];
}

export interface GuardFindingPage {
  knowledge_base: string;
  status: string;
  total: number;
  offset: number;
  next_offset: number | null;
  documents: GuardDocument[];
  values_stored: false;
}
