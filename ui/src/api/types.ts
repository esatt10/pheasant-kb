import type { VisibilityToken } from "../activity/receipt";

export type { VisibilityAnswer, VisibilityToken } from "../activity/receipt";

// Shapes returned by the pheasant HTTP API. Graph node/edge payloads are
// intentionally open (Record) because enrichment attaches type-specific fields.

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
  /** Nodes matching the active type/source filter, before the node limit. */
  matched_nodes?: number;
  filtered?: boolean;
  truncated?: boolean;
}

export interface GraphSlice {
  node_id: string;
  depth: number;
  nodes: GraphNode[];
  links: GraphLink[];
  /** Hop distance from the slice's center, nearest wins. Center is 0. */
  depths?: Record<string, number>;
  /** True when the neighbour budget omitted nodes from this slice. */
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
  node_id: string;
  type?: string;
  label?: string;
  explanation: string;
  provenance?: Record<string, unknown>;
  node?: GraphNode;
}

export interface SourceHealth {
  /** Readable share, rounded down to one decimal: 100 only when nothing failed. */
  percent: number | null;
  status: string;
  readable: number;
  unreadable: number;
  /** Failures taken out since the sync: a removed URL, an archived document. */
  dropped: number;
  as_of?: string | null;
  unreadable_sample: { path: string; error?: string | null }[];
}

export interface SourceRecord {
  id: string;
  name: string;
  type: string;
  path: string;
  enabled: number | boolean;
  config_json?: string;
  last_status?: string;
  /** The share of the source the index can read, from its last sync less any
   * item dropped since; `null` before a sync has finished reading. */
  health?: SourceHealth | null;
  last_indexed_at?: string;
  checkpoint?: Record<string, unknown> | null;
  /** ZIPs currently stored in this UI-owned upload source. */
  uploaded_archives?: string[];
  /** A background sync (registered/triggered with `wait: false`) is running now. */
  syncing?: boolean;
  /** Error from the most recent *background* sync, cleared by the next one. Independent of `last_status`. */
  sync_error?: string | null;
  /** The running job behind `syncing`, with its phase and counter. */
  job?: JobRecord | null;
  /** This source's own slice of that job — its counter, not the whole run's. */
  progress?: SourceProgress | null;
  /** Who answers for this source (Team ready); null when nobody does. */
  owner?: string | null;
  /** Commit evidence for a repository materialized from a remote URL. */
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
  /** "required" — the connector reads this path; "unused" — schema ceremony. */
  path_role: "required" | "unused";
  builtin: boolean;
  managed?: boolean;
}

export interface SourceTypeCatalog {
  types: SourceTypeInfo[];
  /** What to send as `path` for a type whose path_role is "unused". */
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
  /** Per-source structural taxonomy extraction; off unless enabled here. */
  taxonomy?: Record<string, unknown>;
  sync?: Record<string, unknown>;
  connector?: Record<string, unknown>;
  urls?: string[];
  sync_now?: boolean;
  sync_mode?: string;
  /** false = register/sync without blocking the response; poll SourceRecord.syncing instead. Default true. */
  wait?: boolean;
}

export interface FsEntry {
  name: string;
  path: string;
  is_dir: boolean;
  // Root entries only: false when a configured allowlist root isn't mounted.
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

/** Where a hit came from. `source_type` is the *kind* of source, not its name. */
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

/** GET /overview — everything the shell needs to decide what to render. */
export interface Overview {
  knowledge_base: string;
  name: string;
  description?: string;
  version: string;
  sources: SourceRecord[];
  source_count: number;
  indexed_artifacts: number;
  chunk_count: number;
  node_counts: Record<string, number>;
  total_nodes: number;
  total_links: number;
  /** False when there is nothing but the knowledge-base/source scaffolding. */
  has_content: boolean;
  config_path: string;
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

/** One model the region offers (`GET /models`). Never an endpoint or a key. */
export interface CatalogModel {
  id: string;
  label: string;
  family: string | null;
  model: string;
  description: string | null;
  default: boolean;
  /** False when the operator listed it and this process holds no credential for it. */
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

/** The region's model catalog: what a question may be answered with. */
export interface ModelCatalog {
  routing: ModelRoutingSettings;
  /** Whether a caller may pick per question; off, the defaults answer. */
  selectable: boolean;
  chat: CatalogModel[];
  default_chat: string | null;
  decisions: (CatalogModel & { api: string })[];
  default_decision: string | null;
  /** The defaults the deployment provisioned, beside an Admin's choice above. */
  deployment_defaults?: { chat: string | null; decision: string | null };
  /** Whether this caller may choose the region's default models (Admin). */
  can_set_defaults?: boolean;
  embeddings: (CatalogModel & { dimensions: number | null; active: boolean })[];
  embedding: {
    active: string | null;
    model: string | null;
    dimensions: number | null;
    /** `ready`, `reindex_pending` (being re-embedded), `not_indexed` or `fixed` (no catalog). */
    state: string;
    ready: boolean;
    can_change: boolean;
  };
}

export interface AssistantStatus {
  enabled: boolean;
  providers: AssistantProvider[];
  configured_provider: string | null;
  configured_model: string | null;
  allow_session_keys: boolean;
  session: AssistantSession | null;
  /** False means answers are extractive rather than model-synthesized. */
  ready: boolean;
  /** Where the resolvable credential came from, or null when there is none. */
  credential_source: "session" | "environment" | null;
  /** First-word keywords the composer can offer as you type. */
  keywords?: AnswerKeyword[];
}

/** `GET /assistant/voice`: whether the composer may offer dictation. */
export interface VoiceStatus {
  available: boolean;
  /** Why not, when `available` is false. */
  reason: string | null;
  model: string | null;
  /** The cap on one dictation; the composer stops itself there. */
  max_seconds: number;
  sample_rate: number;
}

/** `POST /assistant/voice/session`: one live transcription session to open. */
export interface VoiceSession {
  /** A provider's short-lived secret (`direct`), or the region's one-use relay ticket (`relay`). */
  client_secret: string;
  expires_at: number | null;
  model: string;
  /** The provider's WebSocket (`direct`), or the region's own relay path (`relay`). */
  websocket_url: string;
  sample_rate: number;
  max_seconds: number;
  /** Absent from an older region, which is always `direct`. */
  transport?: "direct" | "relay";
}

/** One first-word keyword (`@table`, `@doc` …) and what it answers with. */
export interface AnswerKeyword {
  keyword: string;
  aliases: string[];
  kind: "inventory" | "search" | "form" | "depth" | "visual" | "scope" | "remove" | "intent" | "watch" | "command" | "live" | "live_source" | "web";
  group: string;
  summary: string;
  example: string;
  /** True for `@pheasant` and the scope keywords, which count anywhere. */
  anywhere: boolean;
}

/** Where a paged inventory listing is, and how to move through it. */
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
  /** Breadcrumb of the section this passage came from; absent unless the
   *  source has taxonomy extraction enabled. */
  heading_path?: string;
  /** Present only when this passage is a remembered assertion rather than a
   *  document, so the UI can say so instead of the reader having to infer it
   *  from a path that starts with a scope directory. */
  memory?: CitationMemory;
  artifact?: CitationMemory & { semantic_type?: string };
  /** `attachment`: read from a file added with the question, before indexing.
   *  `live`: returned by a live source for this question, not stored here. */
  origin?: "attachment" | "live";
  /** The attachment's receipt id when `origin` is `attachment`. */
  receipt_id?: string;
  /** The live source's id for the item, which Keep stores, when `origin` is `live`. */
  item_id?: string;
  /** Where a live item lives in its own system, or the page web research read
   *  (`type: "web_page"`). */
  url?: string;
  /** For a web page: its site and when it was read. */
  site?: string;
  read_at?: string;
}

/** One live source (`GET /live-sources`): another system asked at question time. */
export interface LiveSourceRow {
  name: string;
  /** `@linear`: the keyword that searches this source alone. */
  key: string;
  adapter: "mcp" | "http";
  mode: "live" | "keep_cited" | "sync_selected";
  endpoint: string | null;
  connection: string | null;
  description: string | null;
  calls?: { calls_24h: number; outcomes_24h: Record<string, number>; mean_ms_24h: number | null };
}

export interface LiveSourceList {
  /** Whether the region asks live sources at all. */
  enabled: boolean;
  /** What an unscoped search does: ask them (`include`) or not (`exclude`). */
  default: "include" | "exclude";
  sources: LiveSourceRow[];
}

/** A file added with a question (`POST /assistant/attachments`). */
export interface AttachmentState {
  receipt_id: string;
  relative_path: string;
  source_name: string;
  artifact_id?: string | null;
  /** `reading`: read now, before indexing; `indexed`: read from the index. */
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

/** Whether an answer read before indexing still stands. */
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

/** A question a source's guide can answer, checked by a search. */
export interface SuggestedQuestion {
  question: string;
  source: string;
}

/** `GET /research/settings`: the region's web research and whether a search service is connected (`key` names its variable). */
export interface WebResearchSettings {
  settings: { mode: WebResearchMode; keep: boolean; max_pages: number; results_per_search: number } & Record<
    string,
    unknown
  >;
  defaults: Record<string, unknown>;
  changed: string[];
  changeable: string[];
  modes: WebResearchMode[];
  connected: boolean;
  provider: string;
  key: string;
  source: string;
  updated_at?: string | null;
  updated_by?: string | null;
  /** Where it applies (`services/setting_scopes.py`). */
  scope?: "workspace" | "knowledge_base";
  /** The keys a pooled knowledge base may set for itself. */
  per_knowledge_base?: string[];
  /** The knowledge base it was read for. */
  knowledge_base?: string;
  /** The keys that knowledge base set for itself (the rest follow the workspace). */
  overrides?: string[];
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

export interface MemoryRecord {
  record_id: string;
  scope: MemoryScope;
  subject?: string | null;
  text: string;
  asserted_at: string;
  supersedes?: string | null;
  tags: string[];
  path: string;
  schema_version: number;
  kind: string;
  written_by?: string | null;
  valid_from?: string;
  valid_until?: string | null;
}

export interface MemoryListResponse {
  source: string;
  records: MemoryRecord[];
}

/** A proposal formation has made. Deliberately not a `MemoryRecord`: nothing
 *  here is retrievable, and nothing becomes retrievable until it is promoted. */
export interface MemoryCandidate {
  id: string;
  rule_id: string;
  scope: string;
  subject?: string | null;
  kind: string;
  text: string;
  written_by?: string | null;
  /** Why the rule proposed this: counts, the tokens, the sessions involved. */
  evidence_json?: string | null;
  observations: number;
  sessions: number;
  first_seen: string;
  last_seen: string;
  status: string;
  admitted_by?: string | null;
  record_id?: string | null;
  decided_at?: string | null;
}

/** One ledger row behind a proposal: what was asked, what came back, and the
 *  span that carried it. */
export interface CandidateInteraction {
  id: string;
  trace_id: string;
  span_id: string;
  parent_span_id?: string | null;
  modality: string;
  operation: string;
  principal?: string | null;
  session_id?: string | null;
  started_at: string;
  duration_ms: number | null;
  status: string;
  query_text?: string | null;
  answer_text?: string | null;
  criteria_json?: string | null;
  result_ids_json?: string | null;
  result_paths_json?: string | null;
  result_count?: number | null;
  top_score?: number | null;
}

export interface MemoryCandidateEvidence {
  candidate: MemoryCandidate;
  evidence: Record<string, unknown>;
  interactions: CandidateInteraction[];
  /** How many calls the rule recorded, against how many are still retained —
   *  the hot window ages out from under a pending proposal. */
  named: number;
  found: number;
}

export interface MemoryCandidateListResponse {
  candidates: MemoryCandidate[];
  counts: Record<string, number>;
}

export interface MemoryWriteResponse {
  record: MemoryRecord;
  created: boolean;
  source: string;
  sync?: SyncResult;
}

export interface MemoryConsolidateResponse {
  source?: string;
  skipped?: string;
  report?: {
    archived: number;
    kept: number;
    archived_superseded: string[];
    archived_expired: string[];
  };
  pruned?: string[];
}

/** How memory takes part in one search. Mirrors `MemoryPolicy` server-side. */
export type MemoryMode = "auto" | "off" | "only" | "prefer";

export interface GraphFact {
  subject: string;
  subject_id: string;
  predicate: string;
  /** Object-first phrasing, e.g. "mentioned in". */
  predicate_passive?: string;
  edge_type: string;
  object: string;
  object_id: string;
  object_type: string;
  confidence?: number;
}

/** One recorded step of an agent workflow, for the "what did it do" trace. */
export interface QueryFanoutTiming {
  mode: string;
  phase: "search" | "embedding" | "facts" | "figures";
  query_index?: number | null;
  query_label?: string;
  query_count?: number;
  duration_seconds: number;
  passages?: number;
  /** Facts or figures found, for those two phases. */
  items?: number;
}

export interface WorkflowStep {
  name: string;
  detail: string;
  passages: number;
  duration_seconds?: number | null;
  input_tokens?: number | null;
  output_tokens?: number | null;
  /** The chat, decision or embedding model the step used; several are joined
   *  by ", " in first-use order. Absent or null when it used none. */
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
  /** What would actually run right now, after resolving "auto". */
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

/** A vector backend, with whether its optional dependency is installed here. */
export interface VectorStoreProvider {
  id: string;
  label: string;
  available: boolean;
  hint: string | null;
}

export interface EmbeddingsStatus {
  enabled: boolean;
  /** Config says on AND a usable indexer was actually built. */
  active: boolean;
  provider: string;
  model: string;
  base_url: string;
  api_key_env: string;
  api_key_present: boolean;
  /** `null` = unset, the provider applies the model's own native size. */
  dimensions: number | null;
  batch_size: number;
  store_provider: string;
  store_path: string;
  vector_count: number;
  chunk_count: number;
  /** Fraction of indexed passages that have a vector. */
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

/** A kept artifact as listed: composed files or a saved report, no contents. */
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

/** `GET /artifacts/settings`: in force, the config's defaults, and who changed what. */
export interface ArtifactSettingsView {
  settings: ArtifactSettings;
  defaults: ArtifactSettings;
  changed: string[];
  updated_at?: string | null;
  updated_by?: string | null;
}

export interface ArtifactSummary {
  revision_id?: string;
  publication_status?: string;
  id: string;
  bulk_supported?: boolean;
  semantic_type?: string | null;
  kind: "files" | "report" | "thread";
  title: string;
  created_at: string;
  /** Who kept it: the first level of its folder. */
  owner: string | null;
  /** The source it lives in as knowledge (`artifacts`), and its folder there. */
  source: string | null;
  folder: string | null;
  files: { name: string; language: string | null; previewable: boolean; binary?: boolean; description?: string; media_type?: string; bytes?: number }[];
  has_visual: boolean;
  conversation_id?: string | null;
  /** ui, api or mcp: where it was kept from. */
  channel?: string | null;
  archived_at?: string | null;
  /** Whether the scheduled artifacts sync has indexed it yet. */
  index_status?: "indexed" | "pending" | "archived" | null;
  trace?: { intent?: string | null; accepted?: boolean | null; degraded?: boolean | null; trace_id?: string | null } | null;
}

export interface ArtifactFile {
  name: string;
  language: string | null;
  content?: string;
  content_base64?: string;
}

/** `GET /artifacts/{id}`: the listing entry plus its contents. */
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

/** One side of a disagreement: the cited passage and when its document changed. */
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

/** Two cited documents that disagree (`services.conflicts`). */
export interface EvidenceConflict {
  id: string;
  type: "conflicting" | "opinions" | "outdated" | "misinformation" | string;
  label: string;
  probability: number;
  claim?: string | null;
  a: ConflictSide;
  b: ConflictSide;
  /** Which side changed more recently, when both dates are known. */
  newer?: "a" | "b" | null;
  status: "open" | "resolved";
  judged_at?: string;
  model?: string | null;
  resolution?: { action: string; side?: string | null; note?: string | null; by?: string | null; at?: string | null } | null;
}

/** `GET /conflicts`. */
export interface ConflictPage {
  knowledge_base: string;
  status: string;
  total: number;
  offset: number;
  limit: number;
  conflicts: EvidenceConflict[];
  next_offset: number | null;
}

/** What one answer took (`services.answer_extras.receipt`); cost for operators only. */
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

/** `GET`/`PUT /assistant/reuse/settings`. */
export interface AnswerReuseSettings {
  mode: "off" | "auto";
  ttl_seconds: number;
  modes: ("off" | "auto")[];
  changed: string[];
  updated_at?: string | null;
  updated_by?: string | null;
  /** What is kept: answers held and how often they were reused. */
  stored: { answers: number; hits: number };
  /** Where it applies (`services/setting_scopes.py`). */
  scope?: "workspace" | "knowledge_base";
  /** The keys a pooled knowledge base may set for itself. */
  per_knowledge_base?: string[];
  /** The knowledge base it was read for. */
  knowledge_base?: string;
  /** The keys that knowledge base set for itself (the rest follow the workspace). */
  overrides?: string[];
}

/** One answer's research, as the chat expands it (`services.agentic_web.plan`):
 * each step's time and calls, what was asked outside the region, and what was
 * held back. Present only when web search ran inside the answer (`agentic`). */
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

export interface ChatAnswer {
  termination_reason?: string;
  insufficient_evidence?: boolean;
  /** The answer's research when web search ran inside it (`assistant.web.mode: agentic`). */
  research_plan?: ResearchPlan;
  /** Disagreements among the cited sources (on when `assistant.conflicts.mode`). */
  conflicts?: { mode: string; checked: number; judged: number; reused: number; pairs: EvidenceConflict[]; skipped?: string };
  /** Whether this answer was served from a kept one (`answer_reuse`). */
  reuse?: { hit: boolean; age_seconds?: number; reused_answer_id?: string; sources?: number; kept_as?: string };
  receipt?: AnswerReceipt;
  /** When the newest cited document became searchable (`services/indexing_timings.py`). */
  freshness?: {
    newest_visible_at: string | null;
    newest_source: string | null;
    newest_path: string | null;
    oldest_visible_at: string | null;
    documents: number;
    /** Cited passages read live (in no index yet), when no cited document is indexed. */
    live?: number;
  } | null;
  /** Entities the answer's text names, from its cited documents (`services/answer_entities.py`). */
  entities?: { id: string; label: string; text: string }[];
  /** Documents the asker may not read that would have been searched (a count, never names). */
  withheld?: number;
  /** A watched answer to this question that someone vouched for. */
  verification?: Verification & { artifact_id?: string };
  /** Composed or multi-KB union scope resolved for this answer. */
  workspace_scope?: { knowledge_bases: string[]; native?: string[]; compositions?: unknown[] };
  /** The files asked about, and whether this answer read them. */
  attachments?: AttachmentState[];
  /** `pending` while an attachment read before indexing is not yet indexed. */
  confirmation?: AttachmentConfirmation;
  /** Next questions from the cited sources' guides (no search, no model). */
  suggestions?: SuggestedQuestion[];
  models?: { chat: string | null; decision: string | null };
  model_routing?: {
    mode: ModelRoutingPolicy["mode"];
    candidates: string[];
    /** `null` when the index answered and no model was needed (`not_needed`). */
    selected: string | null;
    criteria: string;
    decision_model: string | null;
    outcome: "decided" | "single_available" | "fallback" | "not_needed";
    /** The answer the routing rules read before any model ran, as the judge saw it. */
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
  /** A composed answer, kept by the region as an artifact (`/artifacts`). */
  artifact?: ArtifactSummary | null;
  /** `inventory`: a question about the knowledge base itself, answered from
   * the index (`describe_knowledge_base` / `list_documents`), not a search. */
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
  /** Which workflow produced this answer. */
  workflow?: string;
  /** The agent's trace; empty for the single-pass workflow. */
  steps?: WorkflowStep[];
  /** Images the cited documents show, for `[fig:n]` markers in `answer`. */
  figures?: Figure[];
  /** How the router read the question. */
  route?: AnswerRoute;
  /** A grounded diagram or the cited images; `pending` while it is drawn. */
  visual?: AnswerVisual | null;
  /** What was searched when the question was a follow-up. */
  search_question?: string;
  /** The Decisions API gates' judgements (`assistant.decisions`); absent
   * when none were asked. `accepted: false` means the answer was returned
   * after the acceptance check rejected it. */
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
  /** The tool result behind an `inventory` answer. */
  inventory?: {
    action: string;
    trigger: "rule" | "keyword";
    tool: string;
    filters: Record<string, unknown>;
    result: Record<string, unknown>;
    /** Present for a paged listing (documents, recent, links). */
    page?: InventoryPage;
  };
  /** The first-word keywords this question was asked with. */
  keywords?: {
    used: string[];
    /** A leading `@word` that is no keyword; it stayed in the question. */
    unknown: string | null;
    form: string | null;
    depth: string | null;
    visual: string | null;
    search: boolean;
  };
  /** Set when a question read close to one about the knowledge base itself
   * but was searched instead: how to ask it explicitly with `@pheasant`. */
  inventory_hint?: string;
  /** Where the answer was allowed to look, when a folder, a file, an
   * exclusion or `@current` / `@dir` / `@exclude` narrowed it. */
  scope?: AnswerScope;
  /** What `@remove` removed (`POST /documents/archive`'s answer). */
  archive?: ArchiveResult;
  /** `@watch`: the watch the answer was kept as, or why it was not. */
  watch?: Watch | { status: "not watched"; reason: string };
  /** `@unwatch`: what stopped being watched. */
  unwatch?: { status: string; unwatched: string[] };
}

/** One document `services.archive` removed, reinstated, or holds out. */
export interface ArchivedDocument {
  source_name: string;
  path: string;
  name: string;
  id: string | null;
  /** `archived` (reinstatable), `removed` (an upload, deleted) or `reinstated`. */
  disposition: "archived" | "removed" | "reinstated";
  reinstatable: boolean;
  archived_at?: string | null;
  archived_by?: string | null;
}

/** `POST /documents/archive` and `POST /documents/reinstate`. */
export interface ArchiveResult {
  knowledge_base: string;
  /** `removed` / `reinstated` here; `queued` for an indexer; `pending` behind a running sync. */
  status: string;
  documents: ArchivedDocument[];
  /** How many were removed; `documents` lists the first 200. */
  documents_total?: number;
  sources: Record<string, { status: string; job_id?: string | null; queued_tasks?: string[] }>;
}

/** `GET /documents/archived`. */
export interface ArchivedListing {
  knowledge_base: string;
  source_name: string | null;
  path_prefix: string | null;
  documents: ArchivedDocument[];
  total: number;
  page: { offset: number; limit: number; returned: number; has_more: boolean };
}

/** The scope an answer was read under (`services.scope`). */
export interface AnswerScope {
  source_name: string | null;
  path_prefix: string | null;
  kind: "file" | "folder" | null;
  /** `source/path` of each document left out. */
  excluded: string[];
  /** Names given to leave out that name no document. */
  unresolved: string[];
  notes: string[];
  keywords: string[];
  /** `@current` / `@dir` with nothing open to read it against. */
  missing: string | null;
}

/** One earlier exchange sent back so a follow-up can be understood. */
export interface HistoryTurn {
  question: string;
  answer: string;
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
    /** One of the vocabulary's shapes (`assistant.visual_specs.KINDS`). */
    kind: string;
    title: string;
    summary: string;
    viewpoint?: string;
    nodes: DiagramNode[];
    edges: DiagramEdge[];
  };
  mermaid?: string | null;
  /** A table visual as Markdown. */
  markdown?: string;
  grounding?: { cited: number; inferred: number; ratio: number };
  figures?: Figure[];
  /** What the view needs to redraw the same passages in another shape. */
  redraw?: { request: string; node_ids: string[]; knowledge_base: string | null; kinds: string[] };
}

/** `POST /assistant/visual`: a visual on demand, with the evidence it drew on. */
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

/** A smaller tool set the same server serves beside `/mcp` (`/mcp/agent`, `/mcp/<extension>`). */
export interface McpProfile {
  name: string;
  url: string | null;
  /** Tools in the profile before role filtering. */
  tools: number;
  description: string;
  /** What `pheasant mcp` takes to serve it over stdio. */
  stdio_args: string[];
}

export interface McpInfo {
  enabled: boolean;
  transports: Record<string, boolean>;
  /** `remote` when the region is reached from another machine: HTTP configs, not stdio. */
  mode?: "remote" | "local";
  server_name?: string;
  /** How a client may authenticate: Microsoft sign-in over OAuth, the shared token, personal keys. */
  auth?: { oauth: boolean; api_token: boolean; personal_keys: boolean };
  streamable_http_url: string | null;
  stdio_command: string[];
  config_path: string;
  tools: McpToolSummary[];
  client_configs: Record<string, string>;
  profiles?: McpProfile[];
  /** One knowledge base, the workspace, or a selection (`mcp_server/kb_endpoints.py`). */
  knowledge_base_urls?: McpKnowledgeBaseUrls | null;
  /** The same scopes over stdio: what `pheasant mcp` takes for each. */
  stdio_scopes?: { this_knowledge_base: string[] | null; workspace: string[]; selection: string[] };
}

export interface McpKnowledgeBaseUrls {
  knowledge_base: string;
  this_knowledge_base: string;
  workspace: string;
  selection: string;
  /** Each smaller tool set (`agent`, an extension's) at each scope. */
  profiles?: Record<string, { this_knowledge_base: string; workspace: string }>;
}

export interface QuickAddResponse {
  status: string;
  sources: { name: string; type: string; path: string; description?: string }[];
  sync_results: SyncResult[];
  /** Names of sources whose first sync was handed off to a background thread (wait: false). */
  syncing: string[];
  /** One token per source whose sync was started (`GET /visibility/wait`). */
  visibility?: VisibilityToken[];
}

/** One node of a document's extracted outline (`GET /taxonomy`). */
export interface TaxonomyNode {
  line: number;
  level: number;
  number?: string | null;
  title: string;
  kind: string;
  path: string;
  children: TaxonomyNode[];
}

/**
 * A numbering defect found while reconciling a series: a gap, a repeated
 * number, or one that goes backwards.
 */
export interface TaxonomyIssue {
  kind: "gap" | "duplicate" | "out_of_order";
  series: string;
  parent: string;
  after?: string | null;
  at?: string | null;
  line: number;
  /** Present on `gap` only: the numbers that are missing between the two,
   * listed up to a bound (`missing_count` is how many there are). */
  missing?: number[];
  /** Present on `gap` only: how many numbers are missing (1.6.7 and later). */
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

// ---------------------------------------------------------------------------
// Background jobs — what the jobs tray renders.
// ---------------------------------------------------------------------------

export interface JobProgress {
  phase: string;
  current: number;
  /** null until the work knows its own size (a sync, until listing finishes). */
  total: number | null;
  detail: string;
  /** 0..1, or null when `total` is unknown — render indeterminate, not 0%. */
  fraction: number | null;
}

/**
 * One source's slice of a job (Phase 35.1).
 *
 * A `sync_all` over eight sources used to be one job with one counter, so the
 * one source that was stuck looked exactly like the seven that were fine.
 * Throughput and ETA are observed server-side from update timings, not
 * reported by the indexer, so they exist even for callers that emit neither.
 */
export interface SourceProgress {
  source: string;
  phase: string;
  current: number;
  /** null until the connector has finished listing. A made-up denominator lies. */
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
  /** Always present, so a UI can say "last update 4s ago" during healthy work. */
  seconds_since_progress: number;
  /** Only true after the server-side stall window — slow is not stuck. */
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
  /** Rollup across `sources`. Kept for callers that predate the per-source split. */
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

// ---------------------------------------------------------------------------
// Uploads and host paths.
// ---------------------------------------------------------------------------

export interface UploadResponse {
  status: string;
  source_name: string;
  path: string;
  stored: { filename: string; path: string; size_bytes: number }[];
  rejected: { filename: string; error: string }[];
  syncing: boolean;
  job_id: string | null;
  /** The write's token (`GET /visibility/wait`); null when nothing was synced. */
  visibility?: VisibilityToken | null;
}

/** `POST /sources/upload` with `background=true`: the job that lands the files. */
export interface UploadAccepted extends Omit<JobRecord, "status"> {
  status: "accepted";
  job_id: string;
  source_name: string;
  files: string[];
  reused: "running" | null;
}

/** `POST /sources/{name}/exports`: the export's job, new or reused. */
export interface ExportJobStart extends JobRecord {
  job_id: string;
  reused: "running" | "ready" | null;
}

/** A finished export job's `result`. */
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
  /** native = not containerised; visible = mounted; not_mounted = needs a bind mount. */
  status: "native" | "visible" | "not_mounted" | "unknown";
  host_path: string;
  container_path: string | null;
  exists: boolean;
  remedy: MountRemedy | null;
  in_container: boolean;
  allowed: boolean;
  policy_error?: string;
}

// ---------------------------------------------------------------------------
// Retrieval tuning.
// ---------------------------------------------------------------------------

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
  /** What actually reaches the workflow once workflow_options is layered on. */
  effective: Record<string, unknown>;
  workflow_options: Record<string, unknown>;
  defaults: Record<string, unknown>;
  field_help: Record<string, string>;
}

// ---------------------------------------------------------------------------
// Live config sections + knowledge-base identity.
// ---------------------------------------------------------------------------

export interface ConfigSection {
  id: string;
  values: Record<string, unknown>;
  /** false means the file is updated but the running process keeps the old value. */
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
  /** Present only when the name changed: renaming orphans the indexed graph. */
  rename: {
    previous: string;
    current: string;
    reindex_required: boolean;
    detail: string;
  } | null;
}

// ---------------------------------------------------------------------------
// Graph diagnostics.
// ---------------------------------------------------------------------------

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

// ---------------------------------------------------------------------------
// The evaluation plane.
//
// Every number here arrives with its denominator, its status and its stated
// limitation, and the UI's job is to keep them together: a value rendered
// without its `denominator` and `status` is exactly the bare score the whole
// plane exists to avoid producing. `value: null` with an
// `insufficient_evidence` status is a real answer — "we could not measure" —
// and must render as a gap rather than as a zero.
// ---------------------------------------------------------------------------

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

/** A batch's live position, read from `/state` rather than from a process. */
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
  /** 0–1, or null when the run has not planned its units yet. */
  fraction?: number | null;
  started_at?: string;
  finished_at?: string | null;
  heartbeat_at?: string | null;
  owner?: string | null;
  /** Above 1 means an earlier attempt was interrupted and this one resumed it. */
  attempts?: number;
  error?: string | null;
  gates_passed?: boolean;
  active?: boolean;
  detail?: string;
  enabled?: boolean;
  promotion_enabled?: boolean;
  auto_trigger?: boolean;
  /** The knowledge base this status describes. */
  knowledge_base?: string;
  /**
   * One word for where retrieval quality stands in this knowledge base, with
   * `reason` saying why and `next_step` what moves it on.
   */
  state?: RetrievalQualityState;
  reason?: string;
  next_step?: string;
  /** Questions recorded for this knowledge base, and how many a batch needs. */
  questions?: number;
  needed?: number;
  /** A run asked for and not finished yet; the beat finishes it. */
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
  /**
   * The metric's own id, which is deliberately not the display label — the
   * vector says `known_positive_retrieval_at_5` where the metric is
   * `known_positive_recall_at_5`. Carried so a client can fetch the
   * calculation behind a tile without duplicating the mapping.
   */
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

// --------------------------------------------------------------------------
// The tuning plane
//
// Where the evaluation types describe *how well* retrieval is doing, these
// describe **which step** of it is failing. The shapes below are the API's,
// verbatim, rather than a UI-convenient flattening of them: a diagnosis is
// evidence for a decision somebody may have to argue with later, and a view
// model that dropped the denominator or the rationale would make that
// impossible on exactly the screen where it matters.

/** One pipeline stage's share of the misses. */
export interface TuningStageEntry {
  stage: string;
  count: number;
}

/**
 * The diagnosis: how misses distribute over the retrieval pipeline.
 *
 * `actionable_share` is the fraction a ranking parameter could plausibly move.
 * It is nullable, and the null means "there were no misses to attribute" —
 * which is not the same as zero, and must not render as a 0% bar.
 */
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

/** A gate is not a metric: it is evaluated before aggregation and blocks. */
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
    /** The configured floor a rollback returns to. */
    base: { values: Record<string, number>; source: string; explanation: string };
    /** The promoted bundle layered over it, if any. */
    overlay: {
      values: Record<string, number>;
      bundle_id: string;
      applied_at: string;
      applied_by: string;
      explanation: string;
    };
    /** Only the parameters where active differs from base. */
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

/** One point on a parameter's sweep: what it was set to, and what that scored. */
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

/**
 * Pipeline behaviour on live traffic.
 *
 * `status` is `insufficient_evidence` until enough searches have been sampled.
 * That is a distinct state from "healthy", and the UI must render it as an
 * absence rather than as zeroes — a 0% empty rate over four searches is not
 * good news, it is no news.
 */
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

/**
 * One measure explained.
 *
 * `does_not_mean` is the load-bearing field. A dashboard of rates gets read
 * confidently and wrongly — a 42% truncation rate looks alarming and is
 * normal, a 0% empty rate looks fine and proves nothing — so the misreading
 * each number invites travels with it rather than living in docs a reader
 * reaches after the mistake.
 */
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

/** A definition of "better", with what it accepts getting worse. */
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

/** One configuration this region served, and what it displaced. */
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

/** One retrieval mechanism scored alone, and what the merge adds over it. */
export interface TuningMechanism {
  metrics: Record<string, number>;
  objective_score: number | null;
  evaluated_queries: number;
  hybrid_gain?: number;
  /** Vector arm only: which embedder produced this score. */
  provider?: string;
  /** False when the score came from the offline `stub` embedder. */
  semantic?: boolean;
}

/**
 * `GET /ready` — whether this process should be receiving traffic, and why
 * not. Answered with a 503 *and this body* when it is not ready.
 */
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

/**
 * `GET /region/status` — what is still waking or warming after the region
 * scaled up from idle. While the database starts, the same path is answered
 * by the api's wake gate (`served_by: "wake_gate"`); `ready` means there is
 * nothing to show.
 */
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
}

/**
 * Where a published sync is between being requested and being indexed. Only
 * `claimed` means an indexer is working on it; `awaiting_claim` is the
 * pre-claim interval a role-split region used to report as nothing at all.
 */
export type QueueTaskState =
  | "awaiting_claim"
  | "retry_scheduled"
  | "claimed"
  | "claim_lapsed"
  | "dead";

export interface QueueTask {
  task_id: string;
  /** The sync request's ledger row, when the queue is listed from the ledger. */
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
  /** 1-based place in line among `awaiting_claim` tasks; null otherwise. */
  position: number | null;
}

/**
 * `GET /queue`. `listing: "unavailable"` means "cannot list", never "empty";
 * `"ledger"` lists the syncs this region asked for (a JetStream queue cannot
 * list its messages), while `depth` still counts the broker's messages.
 */
export interface StageTiming {
  label: string;
  count: number;
  p50: number | null;
  p95: number | null;
  p99: number | null;
}

/** `GET /indexing/timings` (MCP `get_indexing_timings`). */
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

/**
 * `POST /sources/{name}/cancel`. `stage: "running"` stops the live sync at
 * its next item (or inside a long one); `"queued"` means it never starts.
 * Either way everything already indexed is kept.
 */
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

/**
 * How a document renders best, as the region classifies it
 * (`services.source_browser.classify`).
 */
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
  | "text";

export interface BrowseCrumb {
  name: string;
  source: string;
  path: string;
}

/** One flag on a file: what is wrong with it and why (`services/quality.py`). */
export interface QualityFlag {
  code: string;
  severity: "warning" | "error";
  reason: string;
}

export interface FileQuality {
  status: "ok" | "warning" | "error";
  flags: QualityFlag[];
}

/** A folder's health, everything beneath it counted; a source's has the first two only. */
export interface FolderHealth {
  percent: number | null;
  status: string;
  ok?: number;
  warning?: number;
  error?: number;
}

export interface BrowseFolder {
  name: string;
  /** The folder's path inside its source; `""` for a source at the top level. */
  path: string;
  documents: number;
  health?: FolderHealth | null;
  /** Set at the top level, where every folder is a source. */
  source?: string;
  source_type?: string | null;
}

export interface BrowseFile {
  /** `null` for a file the source lists and the index holds nothing for. */
  id: string | null;
  name: string;
  path: string;
  type: string | null;
  extension: string;
  size_bytes?: number | null;
  last_indexed_at?: string | null;
  viewer: DocumentViewer | null;
  language?: string | null;
  /** Where a never-read file was fetched from. */
  url?: string | null;
  quality?: FileQuality;
}

/** One level of a source (`GET /documents/tree`); no source is the sources. */
export interface BrowseResponse {
  knowledge_base: string;
  source: string | null;
  path: string;
  parent: string | null;
  breadcrumbs: BrowseCrumb[];
  /** This folder's health, everything beneath it counted. */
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

/** One document's content for a viewer (`GET /documents/content`). */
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
  };
  breadcrumbs: BrowseCrumb[];
  viewer: DocumentViewer;
  language: string | null;
  content: string | null;
  /**
   * `file` when read from the indexed file; `extracted` for a binary format's
   * indexed text; `chunks` when a text file was not readable here as indexed.
   */
  content_origin: "file" | "extracted" | "chunks" | "masked" | null;
  truncated: boolean;
  outline: DocumentOutlineEntry[];
  /** The line span of the cited passage this document was opened at. */
  focus: {
    chunk_id: string;
    chunk_index?: number;
    start_line?: number | null;
    end_line?: number | null;
    heading_path?: string | null;
    excerpt?: string;
  } | null;
  raw: { available: boolean; mime_type: string | null };
  /**
   * A fetched web page: its URL, and whether the HTML its text was extracted
   * from is held to be shown (`/documents/page`). `null` for anything else.
   */
  page?: { url: string; available: boolean } | null;
}

// -- Syncs: every source's pipeline (`services/sync_pipelines.py`) ---------------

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
  /** The run's OpenTelemetry trace: its spans are in the region's logs under this id. */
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
  /** How often the scheduler syncs this source; null follows the region default. */
  min_interval_seconds: number | null;
  /** Wait while other sources sync. */
  yield_to_content: boolean;
  /** Web: "rendered" reads a script-shell page through a page renderer. */
  fetch?: "direct" | "rendered";
}

/** One fix an unreadable item offers (`services/ingest_monitor.py`). */
export interface IngestFix {
  action: "retry_now" | "retry_tonight" | "use_rendered" | "upload_as_files";
  label: string;
}

/** `GET /ingest/monitor`: each source's lane, freshness, links and unreadable items. */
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
      /** How soon a change should be searchable, by how the source's changes arrive. */
      target: { kind: "pushed" | "connector" | "scheduled"; seconds: number | null; label: string };
      /** Change-to-searchable over the last day, when anything was committed. */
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

/** `GET /entities`: one entity as the caller may see it. */
export interface EntityCard {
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

/** The region's default cadence, and the choices the Syncs page offers. */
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
    /** How often the scheduler syncs it, and whose setting that is. */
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

// --- Connected accounts (`services/connections.py`) -------------------------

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
  /** A browser round trip to the service: "Sign in with GitHub" and friends. */
  browser: boolean;
  fields: ConnectionField[];
  oauth: {
    service: string;
    client_id_env: string;
    client_secret_env: string;
    register_url: string;
    secret_required: boolean;
    scopes: string[];
    /** The region holds an OAuth client for this service: the form is one button. */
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

/** One question people keep asking that the knowledge base does not answer. */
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

/** A question (or artifact) someone watches (`services/watches.py`). */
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
  /** A question is asked again after a sync; anything else is watched for removal. */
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
  /** Someone's word that this answer is right (`services/verification.py`). Never an access rule. */
  verification?: Verification | null;
}

/** A verified answer: who vouched, until when, and whether it still holds. */
export interface Verification {
  by: string;
  at: string;
  until: string | null;
  state: "verified" | "needs_recheck" | "expired";
  version: number;
  lapsed_at: string | null;
  reason: string | null;
}

/** One row of the region's append-only audit trail (`GET /audit`). */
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

/** A person in a pooled knowledge base whose visibility is `members`. */
export interface KnowledgeBaseMember {
  member: string;
  display_name: string;
  added_by: string | null;
  added_at: string | null;
  knowledge_base: string;
  owner: boolean;
  /** `group` for a `group:<name>` member, which admits the whole group. */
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

/** One new answer to a watched question, and what moved to cause it. */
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

/** What happened to something the person watched: removed, archived, restored. */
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

/** `GET /settings/scopes`: every setting section and where it applies. */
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

/** The sensitive content guard's policy (`GET /guard/policy`). */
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
