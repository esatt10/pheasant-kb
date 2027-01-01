import { failed } from "./failure";
import { ambientSignal } from "./ambientSignal";
import type { VisibilityToken } from "../activity/receipt";
import { browserTraceparent } from "../telemetry";
import type {
  CheckedAddress,
  FoundPassages,
  LateChecks,
  SpeedReport,
  EntityCard,
  LoadCoverage,
  LoadReceipt,
  IngestMonitor,
  VisibilityAnswer,
  Watch,
  AuditFilters,
  AuditPage,
  KnowledgeBaseMember,
  Verification,
  WatchChanges,
  WatchList,
  WatchNotice,
  ModelRoutingPolicy,
  ModelRoutingSettings,
  AssistantStatus,
  CancelSyncResult,
  VoiceSession,
  VoiceStatus,
  AnswerDepth,
  AttachResult,
  ChatAnswer,
  ConfirmResult,
  HistoryTurn,
  VisualResponse,
  WorkflowStep,
  ConfigResponse,
  EmbeddingsStatus,
  ExplainResponse,
  FsListing,
  GraphSlice,
  McpInfo,
  NeighborsResponse,
  CompositionOverview,
  NodeLinkGraph,
  Overview,
  QuickAddResponse,
  ConnectionCheck,
  ConnectionRecord,
  ConnectionsResponse,
  SearchMode,
  SearchResponse,
  SourceRecord,
  BrowserJob,
  SourceTypeCatalog,
  SourceWritePayload,
  SyncResult,
  TaxonomyResponse,
  WorkflowCatalog,
  IndexQueueStatus,
  IndexingTimings,
  ReadyStatus,
  RegionStatus,
  Upkeep,
  UpkeepPreview,
  UpkeepRun,
  InventoryPage,
  InventoryListingPage,
  BrowseResponse,
  DocumentContent,
  DocumentVersions,
  PastPages,
  ArchiveResult,
  ArchivedListing,
  LedgerDetail,
  LiveSourceList,
  LiveSourceRow,
  LedgerPage,
  PipelineDetail,
  PipelineList,
  PipelineDefaults,
  PipelineSettings,
  ModelCatalog,
  ExportJobStart,
  UploadAccepted,
} from "./types";
import type {
  AccessList,
  AccessOrganization,
  AccessPerson,
  CapacityRequest,
  DisabledList,
  SessionPolicy,
  FleetReport,
  ModelPrice,
  ModelPrices,
  RegionControls,
  RegionControlsChange,
  TelemetryStatus,
  TelemetryTestResult,
  UsageReport,
  TraceCalls,
  UsageSelection,
  UsageSession,
  UsageSessions,
} from "./admin";
import type {
  Artifact,
  ArtifactSettings,
  ArtifactSettingsView,
  WebResearchSettings,
  WebSearchWorkspace,
  ExaCallsPage,
  ExaCallsQuery,
  ExaSpend,
  ExaWebsetLinked,
  ExaWebsetPreview,
  GuardPolicy,
  GuardFindingPage,
  SettingScopes,
  AnswerReuseSettings,
  ConflictPage,
  EvidenceConflict,
  ArtifactSummary,
  ArtifactWiki,
  ConfigSection,
  ConfigSectionResult,
  EvaluationCohortSummary,
  EvaluationMetricResult,
  EvaluationReport,
  EvaluationRunSummary,
  EvaluationStatus,
  EvaluationTaxonomyEvent,
  EvaluationTrendPoint,
  GraphDiagnostics,
  GraphPath,
  HostPathReport,
  JobRecord,
  KnowledgeGap,
  KnowledgeGapDetail,
  KnowledgeGapList,
  KnowledgeBaseInfo,
  KnowledgeBaseUpdate,
  RetrievalResponse,
  RetrievalSettings,
  TuningBundle,
  TuningExperimentSummary,
  TuningGlossary,
  TuningHealth,
  TuningLineage,
  TuningObjectives,
  TuningTrials,
  TuningParameters,
  TuningReport,
  TuningStatus,
  UploadResponse,
} from "./types";

const API_BASE = import.meta.env.VITE_PHEASANT_API_BASE ?? "/api";
export const apiBase = (): string => API_BASE;

const API_TOKEN_KEY = "pheasant.api.token";
const API_AUTH_REQUIRED_EVENT = "pheasant:api-auth-required";
const API_AUTH_CHANGED_EVENT = "pheasant:api-auth-changed";
const ACCESS_SUSPENDED_EVENT = "pheasant:access-suspended";

export function getApiToken(): string {
  try {
    return sessionStorage.getItem(API_TOKEN_KEY) ?? "";
  } catch {
    return "";
  }
}

export function setApiToken(value: string): void {
  const token = value.trim();
  try {
    if (token) sessionStorage.setItem(API_TOKEN_KEY, token);
    else sessionStorage.removeItem(API_TOKEN_KEY);
  } catch {
  }
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(API_AUTH_CHANGED_EVENT));
  }
}

const KNOWLEDGE_BASE_KEY = "pheasant.knowledge-base";
const KNOWLEDGE_BASE_CHANGED_EVENT = "pheasant:knowledge-base-changed";

export function getActiveKnowledgeBase(): string {
  try {
    return localStorage.getItem(KNOWLEDGE_BASE_KEY) ?? "";
  } catch {
    return "";
  }
}

export function setActiveKnowledgeBase(id: string | null): void {
  try {
    if (id) localStorage.setItem(KNOWLEDGE_BASE_KEY, id);
    else localStorage.removeItem(KNOWLEDGE_BASE_KEY);
  } catch {
  }
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(KNOWLEDGE_BASE_CHANGED_EVENT));
  }
}

if (typeof window !== "undefined") {
  window.addEventListener("storage", (event) => {
    if (event.key === KNOWLEDGE_BASE_KEY) window.dispatchEvent(new Event(KNOWLEDGE_BASE_CHANGED_EVENT));
  });
}

export function onKnowledgeBaseChanged(listener: () => void): () => void {
  window.addEventListener(KNOWLEDGE_BASE_CHANGED_EVENT, listener);
  return () => window.removeEventListener(KNOWLEDGE_BASE_CHANGED_EVENT, listener);
}

export function adoptSignInSession(): boolean {
  if (typeof window === "undefined") return false;
  const match = /(?:^#|&)pheasant_session=([^&]+)/.exec(window.location.hash);
  if (!match) return false;
  setApiToken(decodeURIComponent(match[1]));
  window.history.replaceState(null, "", window.location.pathname + window.location.search);
  return true;
}

export interface AuthConfig {
  telemetry?: { ui_enabled: boolean; sample_ratio: number };
  shared_token: boolean;
  entra: boolean;
  login_url: string | null;
  provider?: string | null;
  providers?: SignInOption[];
}

export interface SignInOption {
  id: string;
  name: string;
  tenant_id: string;
}

export interface AuthIdentity {
  principal: string | null;
  auth_method: string | null;
  display_name?: string;
  roles: string[];
  role: string | null;
  permissions: string[];
  subject?: string;
  tenant_id?: string;
  person: boolean;
}

export interface PersonalKey {
  id: string;
  name: string | null;
  created_at: string | null;
  expires_at: string | null;
  revoked_at: string | null;
  last_used_at: string | null;
}

export function onApiAuthRequired(listener: () => void): () => void {
  if (typeof window === "undefined") return () => undefined;
  const handler = () => listener();
  window.addEventListener(API_AUTH_REQUIRED_EVENT, handler);
  return () => window.removeEventListener(API_AUTH_REQUIRED_EVENT, handler);
}

export function onAccessSuspended(listener: (message: string) => void): () => void {
  if (typeof window === "undefined") return () => undefined;
  const handler = (event: Event) => listener((event as CustomEvent<string>).detail);
  window.addEventListener(ACCESS_SUSPENDED_EVENT, handler);
  return () => window.removeEventListener(ACCESS_SUSPENDED_EVENT, handler);
}

export function onApiAuthChanged(listener: () => void): () => void {
  if (typeof window === "undefined") return () => undefined;
  const handler = () => listener();
  window.addEventListener(API_AUTH_CHANGED_EVENT, handler);
  return () => window.removeEventListener(API_AUTH_CHANGED_EVENT, handler);
}

export function signalApiAuthRequired(): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(API_AUTH_REQUIRED_EVENT));
  }
}

let activeConversation: string | null = null;

export function setActiveConversation(id: string | null): void {
  activeConversation = id || null;
}

const POLLED_PATHS = new Set([
  "/activity",
  "/activity/stream",
  "/jobs",
  "/queue",
  "/indexing/timings",
  "/overview",
  "/knowledge-base/overview",
  "/region/status",
  "/region/upkeep",
  "/ready",
  "/health",
  "/sources",
  "/sync/status",
  "/sync/pipelines",
  "/ingest/status",
  "/evaluation/status",
  "/tuning/status",
  "/assistant/status",
]);

export function isPoll(path: string, method?: string): boolean {
  if (method && method.toUpperCase() !== "GET") return false;
  const bare = path.split("?")[0].replace(/^\/api(?=\/)/, "");
  return POLLED_PATHS.has(bare) || /^\/jobs\/[^/]+$/.test(bare);
}

let aimedAt: string | undefined;

export function inBase<T>(knowledgeBase: string | undefined, run: () => T): T {
  if (knowledgeBase === undefined) return run();
  const before = aimedAt;
  aimedAt = knowledgeBase;
  try {
    return run();
  } finally {
    aimedAt = before;
  }
}

export function requestHeaders(initial?: HeadersInit, json = true, poll = false): Headers {
  const headers = new Headers(initial);
  if (json && !headers.has("accept")) headers.set("accept", "application/json");
  if (json && !headers.has("content-type")) headers.set("content-type", "application/json");
  if (!headers.has("x-pheasant-modality")) headers.set("x-pheasant-modality", "ui");
  if (poll) {
    headers.set("x-pheasant-poll", "1");
  } else if (activeConversation && !headers.has("x-pheasant-session")) {
    headers.set("x-pheasant-session", activeConversation);
  }
  const parent = browserTraceparent();
  if (parent && !headers.has("traceparent")) headers.set("traceparent", parent);
  const knowledgeBase = aimedAt ?? getActiveKnowledgeBase();
  if (knowledgeBase && !headers.has("x-pheasant-knowledge-base")) {
    headers.set("x-pheasant-knowledge-base", knowledgeBase);
  }
  if (!headers.has("x-pheasant-capabilities")) {
    headers.set("x-pheasant-capabilities", "composition_v1");
  }
  const token = getApiToken();
  if (token && !headers.has("authorization")) {
    headers.set("authorization", `Bearer ${token}`);
  }
  return headers;
}

export function inKnowledgeBase(knowledgeBase: string | undefined): { headers?: HeadersInit } {
  return knowledgeBase ? { headers: { "x-pheasant-knowledge-base": knowledgeBase } } : {};
}

function numericEnv(value: unknown, fallback: number): number {
  const parsed = Number(value ?? fallback);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : fallback;
}

const GRAPH_NODE_LIMIT = numericEnv(import.meta.env.VITE_PHEASANT_GRAPH_NODE_LIMIT, 1200);
const GRAPH_LINK_LIMIT = numericEnv(import.meta.env.VITE_PHEASANT_GRAPH_LINK_LIMIT, 3600);

export class ApiError extends Error {
  readonly status: number;
  readonly code: string | null;
  readonly retryable: boolean;

  constructor(message: string, status: number, code: string | null = null, retryable = false) {
    super(message);
    this.status = status;
    this.code = code;
    this.retryable = retryable;
  }
}

class AnswerRefused extends Error {}

const RESUME_AFTER_HIDDEN_MS = 3000;
const COLLECT_EVERY_MS = 1500;
const COLLECT_FOR_MS = 20 * 60 * 1000;

interface KeptAnswer {
  answer_id: string;
  status: "running" | "answered" | "done" | "failed";
  steps: WorkflowStep[];
  answer: ChatAnswer | null;
  error: string | null;
}

export async function collectAnswer(
  answerId: string,
  {
    onStep,
    onAnswer,
    signal,
    steps = 0,
    answer = null,
  }: {
    onStep?: (step: WorkflowStep) => void;
    onAnswer?: (answer: ChatAnswer) => void;
    signal?: AbortSignal;
    steps?: number;
    answer?: ChatAnswer | null;
  } = {},
): Promise<ChatAnswer> {
  const deadline = Date.now() + COLLECT_FOR_MS;
  let seen = steps;
  let given = answer;
  for (;;) {
    if (signal?.aborted) throw new DOMException("The question was cancelled", "AbortError");
    let kept: KeptAnswer | null = null;
    try {
      kept = await request<KeptAnswer>(`/assistant/chat/answers/${encodeURIComponent(answerId)}`, { signal });
    } catch (error) {
      if (signal?.aborted) throw error;
      if (error instanceof ApiError && error.status === 404) {
        throw new Error("The connection dropped and the region no longer holds this answer. Ask again.");
      }
      if (error instanceof ApiError && error.status < 500 && error.status !== 429) throw error;
    }
    if (kept) {
      for (const step of kept.steps.slice(seen)) onStep?.(step);
      seen = Math.max(seen, kept.steps.length);
      if (kept.status === "failed") throw new Error(kept.error || "The answer failed");
      if (kept.answer && (kept.status === "done" || !given)) {
        given = kept.answer;
        onAnswer?.(kept.answer);
      }
      if (kept.status === "done" && kept.answer) return kept.answer;
    }
    if (Date.now() > deadline) throw new Error("The answer did not finish in time. Ask again.");
    await new Promise((resolve) => setTimeout(resolve, COLLECT_EVERY_MS));
  }
}

export function errorDetail(body: unknown, fallback: string): string {
  if (!body || typeof body !== "object") return fallback;
  const detail = (body as { detail?: unknown }).detail;
  if (typeof detail === "string") return detail;
  if (!Array.isArray(detail)) return fallback;

  const messages = detail.flatMap((issue) => {
    if (typeof issue === "string") return [issue];
    if (!issue || typeof issue !== "object") return [];
    const { loc, msg } = issue as { loc?: unknown; msg?: unknown };
    if (typeof msg !== "string") return [];
    const location = Array.isArray(loc)
      ? loc.filter((part): part is string | number => typeof part === "string" || typeof part === "number").join(".")
      : "";
    return [location ? `${location}: ${msg}` : msg];
  });
  return messages.length > 0 ? messages.join("; ") : fallback;
}

function invalidJsonResponse(requestPath: string, contentType: string | null): string {
  if (/^\/(?:api\/)?tables\/(ask|query)(?:\?|$)/.test(requestPath)) {
    return "No calculation was returned. Check the API and isolated table worker, then retry.";
  }
  const responseType = contentType || "an unrecognized content type";
  return (
    "The API request to " +
    requestPath +
    " returned " +
    responseType +
    " instead of JSON. Check the UI API base and proxy; a separately hosted UI must send API requests to the Pheasant server."
  );
}

export type SettingScope = { knowledgeBase: string | null } | undefined;

function scopedInit(scope: SettingScope): RequestInit | undefined {
  if (!scope) return undefined;
  return { headers: { "x-pheasant-knowledge-base": scope.knowledgeBase ?? "" } };
}

function scopedWrite(changes: object, scope: SettingScope): RequestInit {
  const body = scope ? { ...changes, scope: scope.knowledgeBase ? "knowledge_base" : "workspace" } : changes;
  return { method: "PUT", ...scopedInit(scope), body: JSON.stringify(body) };
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const { headers: initialHeaders, ...requestInit } = init ?? {};
  const fetchInit = {
    ...requestInit,
    signal: requestInit.signal ?? ambientSignal(),
    headers: requestHeaders(initialHeaders, true, isPoll(path, requestInit.method)),
  };
  let requestPath = `${API_BASE}${path}`;
  let response = await fetch(requestPath, fetchInit);
  const isGet = !requestInit.method || requestInit.method.toUpperCase() === "GET";
  if (
    !API_BASE &&
    isGet &&
    response.headers.get("content-type")?.toLowerCase().includes("text/html")
  ) {
    requestPath = `/api${path}`;
    response = await fetch(requestPath, fetchInit);
  }
  if (response.status === 401) signalApiAuthRequired();
  const contentType = response.headers.get("content-type");
  const responseText = await response.text();
  let body: unknown;
  let isJson = true;
  try {
    body = JSON.parse(responseText);
  } catch {
    isJson = false;
  }
  if (!response.ok) {
    let detail = isJson
      ? errorDetail(body, failed(response))
      : response.status >= 502
        ? failed(response)
        : invalidJsonResponse(requestPath, contentType);
    let code: string | null = null;
    let retryable = false;
    if (body && typeof body === "object") {
      const fields = body as { code?: unknown; retryable?: unknown };
      code = typeof fields.code === "string" ? fields.code : null;
      retryable = fields.retryable === true;
    }
    if (code === "ACCESS_SUSPENDED" && typeof window !== "undefined") {
      window.dispatchEvent(new CustomEvent(ACCESS_SUSPENDED_EVENT, { detail }));
    }
    const sent = fetchInit.headers.get("x-pheasant-knowledge-base");
    if (code === "UNKNOWN_KNOWLEDGE_BASE" && sent && sent === getActiveKnowledgeBase()) {
      setActiveKnowledgeBase(null);
    }
    throw new ApiError(detail, response.status, code, retryable);
  }
  if (response.status === 204) return undefined as T;
  if (!isJson) {
    throw new ApiError(invalidJsonResponse(requestPath, contentType), response.status);
  }
  return body as T;
}

export async function saveDownload(path: string, fallback: string): Promise<string> {
  const response = await fetch(`${API_BASE}${path}`, {
    headers: requestHeaders(undefined, false),
  });
  if (response.status === 401) signalApiAuthRequired();
  if (!response.ok) {
    const detail = await response.json().then((body) => body?.detail).catch(() => null);
    throw new ApiError(detail ? String(detail) : failed(response), response.status);
  }
  const disposition = response.headers.get("content-disposition") ?? "";
  const name = /filename="?([^";]+)"?/.exec(disposition)?.[1] ?? fallback;
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
  return name;
}

const UPLOAD_PATHS = new WeakMap<File, string>();

export function setUploadPath(file: File, path: string): void {
  UPLOAD_PATHS.set(file, path);
}

export function uploadPath(file: File): string {
  const picked = (file as File & { webkitRelativePath?: string }).webkitRelativePath;
  return UPLOAD_PATHS.get(file) || picked || file.name;
}

export function qs(
  params: Record<string, string | number | boolean | string[] | undefined>,
): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined) continue;
    if (Array.isArray(value)) value.forEach((v) => search.append(key, v));
    else search.append(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

export interface GraphQueryOptions {
  excludeTypes?: string[];
  types?: string[];
  source?: string;
}

function personFilter({ principal, ...rest }: UsageSelection): Record<string, string | undefined> {
  return { ...rest, person: principal };
}

export interface CurrentWorkspace {
  workspace_id: string | null;
  name?: string;
  scope: "pool" | "none" | "workspace";
  operator: boolean;
  default?: boolean;
}

export const api = {
  health: () => request<{ status: string }>("/health"),
  ready: async (): Promise<ReadyStatus> => {
    const response = await fetch(`${API_BASE}/ready`, { headers: requestHeaders(undefined, true, true) });
    try {
      return (await response.json()) as ReadyStatus;
    } catch {
      return { status: "not_ready", reason: failed(response) };
    }
  },
  regionStatus: async (): Promise<RegionStatus | null> => {
    const response = await fetch(`${API_BASE}/region/status`, {
      headers: requestHeaders(undefined, true, true),
    });
    if (response.status === 404) return null;
    const body = await response.json();
    if (!body || typeof body !== "object" || !("status" in (body.region ?? body))) {
      throw new Error(`no region status (HTTP ${response.status})`);
    }
    return (body.region ?? body) as RegionStatus;
  },
  upkeep: () => request<Upkeep>("/region/upkeep"),
  previewUpkeep: () => request<UpkeepPreview>("/region/upkeep/run", { method: "POST", body: "{}" }),
  applyUpkeep: (previewId: string) =>
    request<UpkeepRun>("/region/upkeep/run", {
      method: "POST",
      body: JSON.stringify({ apply: true, preview_id: previewId }),
    }),
  restoreHeld: (id: string) =>
    request<{ state: string }>(`/region/upkeep/holds/${encodeURIComponent(id)}/restore`, { method: "POST" }),
  removeHeld: (id: string) =>
    request<{ state: string }>(`/region/upkeep/holds/${encodeURIComponent(id)}`, { method: "DELETE" }),
  decideRepairs: (repairs: string[], choice: "again" | "drop") =>
    request<{ changed: string[] }>("/region/upkeep/repairs", {
      method: "POST",
      body: JSON.stringify({ repairs, choice }),
    }),
  indexQueue: () => request<IndexQueueStatus>("/queue"),
  indexingTimings: (hours = 24, recent = 20) =>
    request<IndexingTimings>(`/indexing/timings?hours=${hours}&recent=${recent}`),
  overview: () => request<Overview>("/overview"),
  compositionOverview: () => request<CompositionOverview>("/knowledge-base/overview"),
  currentWorkspace: () => request<CurrentWorkspace>("/workspaces/current"),

  graph: (options: GraphQueryOptions = {}) =>
    request<NodeLinkGraph>(
      `/graph${qs({
        limit: GRAPH_NODE_LIMIT,
        link_limit: GRAPH_LINK_LIMIT,
        exclude_types: options.excludeTypes?.length ? options.excludeTypes.join(",") : undefined,
        types: options.types?.length ? options.types.join(",") : undefined,
        source: options.source,
      })}`,
    ),
  graphSlice: (
    nodeId: string,
    depth = 1,
    options: {
      limit?: number;
      edgeTypes?: string[];
      excludeEdgeTypes?: string[];
      excludeTypes?: string[];
    } = {},
  ) =>
    request<GraphSlice>(
      `/graph/slice${qs({
        node_id: nodeId,
        depth,
        limit: options.limit,
        edge_types: options.edgeTypes?.join(","),
        exclude_edge_types: options.excludeEdgeTypes?.join(","),
        exclude_types: options.excludeTypes?.length
          ? options.excludeTypes.join(",")
          : undefined,
      })}`,
    ),
  graphNeighbors: (nodeId: string, depth = 2, edgeTypes?: string[]) =>
    request<NeighborsResponse>(
      `/graph/neighbors${qs({ node_id: nodeId, depth, edge_types: edgeTypes?.join(",") })}`,
    ),
  explain: (nodeId: string) =>
    request<ExplainResponse>(`/nodes/explain${qs({ node_id: nodeId })}`),
  fileSummary: (path: string, sourceName?: string) =>
    request<Record<string, unknown>>(`/files/summary${qs({ path, source_name: sourceName })}`),
  nodeContent: (nodeId: string) =>
    request<{ node_id: string; content: string | null }>(`/nodes/content${qs({ node_id: nodeId })}`),

  taxonomy: (options: { source?: string; path?: string } = {}) =>
    request<TaxonomyResponse>(`/taxonomy${qs({ source: options.source, path: options.path })}`),

  sources: () => request<SourceRecord[]>("/sources"),
  browserJobs: () =>
    request<{ jobs: BrowserJob[] }>("/me/browser-jobs").then(
      (answer) => answer.jobs ?? [],
      () => [] as BrowserJob[],
    ),
  sourceTypes: () => request<SourceTypeCatalog>("/sources/types"),
  checkAddresses: (targets: string[], connection?: string) =>
    request<{ addresses: CheckedAddress[]; readable: number }>("/activity/sync-preview", {
      method: "POST", body: JSON.stringify({ targets, connection }),
    }),
  loadReceipt: (name: string) =>
    request<{ receipt: LoadReceipt | null; coverage: LoadCoverage | null }>(
      `/sources/${encodeURIComponent(name)}/wait${qs({ until: "words", timeout_seconds: 0 })}`),
  quickAdd: (body: {
    target?: string;
    targets?: string[];
    name?: string;
    split?: boolean;
    sync_now?: boolean;
    wait?: boolean;
    connection?: string;
  }) =>
    request<QuickAddResponse>("/sources/quick-add", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  connections: () => request<ConnectionsResponse>("/connections"),
  connect: (body: {
    provider: string;
    fields: Record<string, string>;
    name?: string;
    method?: string;
    verify?: boolean;
  }) =>
    request<{ status: string; connection: ConnectionRecord }>("/connections", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  startSignIn: (body: {
    provider: string;
    name?: string;
    client_id?: string;
    client_secret?: string;
    return_to?: string;
  }) =>
    request<{ authorize_url: string; name: string; expires_at: string }>(
      "/connections/oauth/start",
      { method: "POST", body: JSON.stringify(body) },
    ),
  testConnection: (name: string) =>
    request<{ connection: ConnectionRecord; check: ConnectionCheck }>(
      `/connections/${encodeURIComponent(name)}/test`,
      { method: "POST" },
    ),
  removeConnection: (name: string, force = false) =>
    request<{ status: string }>(
      `/connections/${encodeURIComponent(name)}${force ? "?force=true" : ""}`,
      { method: "DELETE" },
    ),
  registerSource: (body: SourceWritePayload & { name: string; path: string }) =>
    request<{ status: string; source: Record<string, unknown> }>("/sources", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  updateSource: (name: string, body: SourceWritePayload) =>
    request<{ status: string; source: Record<string, unknown> }>(
      `/sources/${encodeURIComponent(name)}`,
      { method: "PUT", body: JSON.stringify(body) },
    ),
  disableSource: (name: string) =>
    request<{ status: string }>(`/sources/${encodeURIComponent(name)}/disable`, { method: "POST" }),
  removeSource: (name: string) =>
    request<{ status: string }>(`/sources/${encodeURIComponent(name)}`, { method: "DELETE" }),
  promoteSource: (name: string, write = false) =>
    request<{ status: string; yaml_patch: string; wrote_config: boolean }>(
      `/sources/${encodeURIComponent(name)}/promote`,
      { method: "POST", body: JSON.stringify({ write }) },
    ),
  syncSource: (name: string, mode = "incremental", wait = false) =>
    request<SyncResult | { status: string; source_id: string; request_id?: string }>(
      `/sync/${encodeURIComponent(name)}`,
      { method: "POST", body: JSON.stringify({ mode, wait }) },
    ),
  previewSyncRun: (source_name: string, mode: "incremental" | "full") =>
    request<{ knowledge_base: string; source_name: string; source_type: string; mode: string;
      preview_token: string; steps: string[]; duration: string; calls: string; web: string;
      writes: string; limitations: string[] }>("/activity/sync-preview", {
      method: "POST", body: JSON.stringify({ source_name, mode }),
    }),
  runPreviewedSync: (source_name: string, mode: "incremental" | "full", preview_token: string) =>
    request<{ status: string; job_id?: string | null; queued_tasks?: string[] }>("/activity/sync-run", {
      method: "POST", body: JSON.stringify({ source_name, mode, preview_token }),
    }),
  cancelSync: (name: string, reason?: string) =>
    request<CancelSyncResult>(`/sources/${encodeURIComponent(name)}/cancel`, {
      method: "POST",
      body: JSON.stringify({ reason: reason ?? null, requested_by: "web UI" }),
    }),
  syncAll: (mode = "incremental", wait = false) =>
    request<{ results: SyncResult[] } | { status: string; sources: string[] }>("/sync", {
      method: "POST",
      body: JSON.stringify({ mode, wait }),
    }),

  fsList: (path?: string) => request<FsListing>(`/fs/list${qs({ path })}`),

  search: (
    query: string,
    mode: SearchMode = "hybrid",
    maxResults = 10,
    criteria: { source_name?: string | null; source_types?: string[] | null } = {},
  ) =>
    request<SearchResponse>("/search", {
      method: "POST",
      body: JSON.stringify({ query, mode, max_results: maxResults, ...criteria }),
    }),

  searchAhead: (query: string, signal?: AbortSignal) =>
    request<SearchResponse>("/search", { method: "POST", signal, body: JSON.stringify({ query, mode: "hybrid", max_results: 8 }) }),
  speed: (days: number) => request<SpeedReport>(`/speed${qs({ days })}`),
  answerChecks: (id: string, wait: number, signal?: AbortSignal) =>
    request<LateChecks>(`/assistant/answers/${encodeURIComponent(id)}/checks${qs({ wait })}`, { signal }),

  access: () => request<AccessList>("/access"),
  grantAccess: (body: { email: string; role: string; organization?: string | null }) =>
    request<{ status: string; grant: AccessPerson; sign_in_url: string | null }>("/access/grants", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  revokeAccess: (grantId: string) =>
    request<{ status: string }>(`/access/grants/${encodeURIComponent(grantId)}`, {
      method: "DELETE",
    }),
  connectOrganization: (body: {
    tenant_id: string;
    name?: string;
    domains?: string[];
    default_role?: string | null;
  }) =>
    request<{ status: string; organization: AccessOrganization }>("/access/organizations", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  disconnectOrganization: (tenantId: string) =>
    request<{ status: string; grants_removed: number }>(
      `/access/organizations/${encodeURIComponent(tenantId)}`,
      { method: "DELETE" },
    ),
  disabledPeople: () => request<DisabledList>("/access/disabled"),
  disablePerson: (body: { person: string; display_name?: string | null }) =>
    request<{ status: string; key: string; credentials_revoked: number }>("/access/disabled", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  enablePerson: (person: string) =>
    request<{ status: string }>(`/access/disabled/${encodeURIComponent(person)}`, {
      method: "DELETE",
    }),
  setSessionPolicy: (body: { session_hours?: number; session_idle_minutes?: number }) =>
    request<SessionPolicy>("/access/sessions", { method: "PUT", body: JSON.stringify(body) }),
  usage: (days: number) => request<UsageReport>(`/usage${qs({ days })}`),
  modelPrices: () => request<ModelPrices>("/models/prices"),
  setModelPrices: (prices: Record<string, Partial<ModelPrice> | null>) =>
    request<ModelPrices>("/models/prices", { method: "PUT", body: JSON.stringify({ prices }) }),
  regionControls: () => request<RegionControls>("/region/controls"),
  setRegionControls: (change: RegionControlsChange) =>
    request<RegionControls>("/region/controls", {
      method: "PUT",
      body: JSON.stringify(change),
    }),
  telemetry: (windowHours = 24) =>
    request<TelemetryStatus>(`/telemetry?window_hours=${encodeURIComponent(windowHours)}`),
  testTelemetry: (destination: string) =>
    request<TelemetryTestResult>("/telemetry/test", {
      method: "POST",
      body: JSON.stringify({ destination }),
    }),
  usageSessions: (
    days: number,
    selection: UsageSelection,
    calls: TraceCalls = "questions",
    match?: string,
  ) =>
    request<UsageSessions>(
      `/usage/sessions${qs({ days, calls, match: match || undefined, ...personFilter(selection) })}`,
    ),
  usageSession: (session: string, days: number, calls: TraceCalls = "questions", match?: string) =>
    request<UsageSession>(
      `/usage/sessions/${encodeURIComponent(session)}${qs({ days, calls, match: match || undefined })}`,
    ),
  downloadUsageTraces: async (
    days: number,
    selection: UsageSelection & { session?: string; calls?: TraceCalls; match?: string },
  ): Promise<string> => {
    const { session, calls = "questions", match, ...filter } = selection;
    const searched = match || undefined;
    const path = session
      ? `/usage/sessions/${encodeURIComponent(session)}/export${qs({ days, calls, match: searched })}`
      : `/usage/traces/export${qs({ days, calls, match: searched, ...personFilter(filter) })}`;
    return saveDownload(path, "pheasant-traces.jsonl");
  },
  downloadUsageExport: (days: number, format: "csv" | "json") =>
    saveDownload(`/usage/export${qs({ days, format })}`, `pheasant-usage.${format === "csv" ? "zip" : "json"}`),
  fleet: () => request<FleetReport>("/fleet"),
  createKnowledgeBase: (body: { name: string; description?: string; admins?: string[] }) =>
    request<{
      status: string;
      knowledge_base: { slot: string; name: string; url: string | null };
      sign_in_url: string | null;
      slots_free: number;
    }>("/fleet/knowledge-bases", { method: "POST", body: JSON.stringify(body) }),
  requestCapacity: (body: { quantity: number; reason: string; kind: string }) =>
    request<{ status: string; request: CapacityRequest }>("/fleet/requests", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  resolveCapacityRequest: (id: string, body: { status: string; note: string }) =>
    request<{ status: string; request: CapacityRequest }>(
      `/fleet/requests/${encodeURIComponent(id)}`,
      { method: "PATCH", body: JSON.stringify(body) },
    ),

  models: () => request<ModelCatalog>("/models"),
  saveModelRouting: (configuration: ModelRoutingPolicy) =>
    request<ModelRoutingSettings>("/models/routing", {
      method: "PUT",
      body: JSON.stringify(configuration),
    }),
  setDefaultModels: (defaults: { chat?: string | null; decision?: string | null }) =>
    request<ModelCatalog>("/models/defaults", {
      method: "PUT",
      body: JSON.stringify(defaults),
    }),
  selectEmbedding: (embedding: string) =>
    request<ModelCatalog & { status: string }>("/models/embedding", {
      method: "PUT",
      body: JSON.stringify({ embedding }),
    }),

  assistantStatus: (sessionId?: string | null) =>
    request<AssistantStatus>(`/assistant/status${qs({ session_id: sessionId ?? undefined })}`),
  voiceStatus: (sessionId?: string | null) =>
    request<VoiceStatus>(`/assistant/voice${qs({ session_id: sessionId ?? undefined })}`),
  voiceSession: (sessionId?: string | null) =>
    request<VoiceSession>("/assistant/voice/session", {
      method: "POST",
      body: JSON.stringify({ session_id: sessionId ?? null }),
    }),
  assistantKey: (body: {
    provider: string;
    api_key: string;
    model?: string;
    base_url?: string;
  }) =>
    request<{ session_id: string; session: { provider: string; expires_at: string } }>(
      "/assistant/key",
      { method: "POST", body: JSON.stringify(body) },
    ),
  assistantRevoke: (sessionId: string) =>
    request<{ revoked: boolean }>(`/assistant/key${qs({ session_id: sessionId })}`, {
      method: "DELETE",
    }),
  workflows: () => request<WorkflowCatalog>("/assistant/workflows"),
  inventoryPage: (
    endpoint: InventoryPage["endpoint"],
    params: InventoryPage["params"],
    offset: number,
    limit: number,
  ) =>
    request<InventoryListingPage>(
      `${endpoint === "/documents/links" ? "/documents/links" : "/documents"}${qs({
        ...params,
        offset,
        limit,
      })}`,
    ),
  attach: (documents: { relative_path: string; text: string }[], knowledgeBase = getActiveKnowledgeBase()) =>
    request<AttachResult>("/assistant/attachments", {
      method: "POST",
      headers: { "x-pheasant-knowledge-base": knowledgeBase },
      body: JSON.stringify({ documents, content_encoding: "base64", knowledge_base: knowledgeBase || null }),
    }),
  confirmAttachments: (body: {
    question: string;
    attachments: string[];
    cited: string[];
    session_id?: string | null;
    conversation_id?: string | null;
  }) =>
    request<ConfirmResult>("/assistant/attachments/confirm", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  chat: (body: {
    question: string;
    session_id?: string | null;
    mode?: string;
    max_results?: number;
    source_name?: string | null;
    workflow?: string | null;
    options?: Record<string, unknown>;
    model?: string | null;
    decision_model?: string | null;
    model_routing?: Partial<ModelRoutingPolicy> | null;
    knowledge_bases?: string[] | null;
    composition_v1?: boolean;
  }) =>
    request<ChatAnswer>("/assistant/chat", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  chatStream: async (
    body: {
      question: string;
      session_id?: string | null;
      mode?: string;
      max_results?: number;
      source_name?: string | null;
      source_names?: string[] | null;
      knowledge_bases?: string[] | null;
      composition_v1?: boolean;
      intent?: "knowledge" | "procedural" | "compose" | null;
      path_prefix?: string | null;
      live?: "include" | "exclude" | "only" | null;
      exclude_documents?: string[] | null;
      current_document?: string | null;
      current_directory?: string | null;
      source_types?: string[] | null;
      exclude_source_types?: string[] | null;
      workflow?: string | null;
      options?: Record<string, unknown>;
      memory?: string | null;
      artifact_policy?: string | null;
      artifacts?: string | null;
      web?: string | null;
      save?: boolean | null;
      conversation_id?: string | null;
      history?: HistoryTurn[];
      depth?: AnswerDepth | null;
      visual?: "none" | "diagram" | "image" | null;
      answer_id?: string | null;
      attachments?: string[] | null;
      model?: string | null;
      decision_model?: string | null;
      model_routing?: Partial<ModelRoutingPolicy> | null;
      as_of?: string | null;
    },
    onStep: (step: WorkflowStep) => void,
    signal?: AbortSignal,
    onAnswer?: (answer: ChatAnswer) => void,
    onDraft?: (delta: string) => void,
    onPassages?: (found: FoundPassages) => void,
  ): Promise<ChatAnswer> => {
    const stream = new AbortController();
    const cancel = () => stream.abort();
    signal?.addEventListener("abort", cancel);
    let hiddenAt: number | null = null;
    const onVisibility = () => {
      if (document.visibilityState === "hidden") hiddenAt = Date.now();
      else if (hiddenAt !== null && Date.now() - hiddenAt >= RESUME_AFTER_HIDDEN_MS) stream.abort();
    };
    const answerId = body.answer_id ?? null;
    if (answerId) document.addEventListener("visibilitychange", onVisibility);
    let answer: ChatAnswer | null = null;
    let steps = 0;
    try {
      const response = await fetch(`${API_BASE}/assistant/chat/stream`, {
        method: "POST",
        headers: requestHeaders(),
        body: JSON.stringify(body),
        signal: stream.signal,
      });
      if (response.status === 401) signalApiAuthRequired();
      if (!response.ok || !response.body) {
        let detail = failed(response);
        try {
          detail = errorDetail(await response.json(), detail);
        } catch {
        }
        throw new ApiError(detail, response.status);
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const frames = buffer.split("\n\n");
        buffer = frames.pop() ?? "";
        for (const frame of frames) {
          const line = frame.split("\n").find((l) => l.startsWith("data:"));
          if (!line) continue;
          const event = JSON.parse(line.slice(5).trim());
          if (event.type === "step") {
            steps += 1;
            onStep(event);
          } else if (event.type === "passages") {
            onPassages?.({ found: event.found, passages: event.passages });
          } else if (event.type === "draft" && typeof event.delta === "string") {
            onDraft?.(event.delta);
          } else if (event.type === "answer") {
            answer = event.answer as ChatAnswer;
            onAnswer?.(answer);
            if (answer.visual?.status !== "pending") {
              void reader.cancel().catch(() => undefined);
              return answer;
            }
          } else if (event.type === "visual" && answer !== null) {
            const current = answer as ChatAnswer;
            answer = { ...current, visual: event.visual, steps: event.steps ?? current.steps };
            onAnswer?.(answer);
          } else if (event.type === "error") throw new AnswerRefused(event.error);
        }
      }
      const pending = answer !== null && (answer as ChatAnswer).visual?.status === "pending";
      if (answer && !(pending && answerId)) return answer;
      if (!answerId) throw new Error("the answer stream closed before an answer arrived");
    } catch (error) {
      if (signal?.aborted || error instanceof AnswerRefused || error instanceof ApiError || !answerId) {
        throw error;
      }
    } finally {
      signal?.removeEventListener("abort", cancel);
      document.removeEventListener("visibilitychange", onVisibility);
    }
    return collectAnswer(answerId, { onStep, onAnswer, signal, steps, answer });
  },

  visualize: (body: {
    request: string;
    node_ids?: string[];
    kind?: string | null;
    session_id?: string | null;
    source_name?: string | null;
    conversation_id?: string | null;
  }) =>
    request<VisualResponse>("/assistant/visual", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  mediaObjectUrl: async (nodeId: string, knowledgeBase?: string): Promise<string> => {
    const response = await fetch(`${API_BASE}/media${qs({ node_id: nodeId })}`, {
      headers: requestHeaders(inKnowledgeBase(knowledgeBase).headers),
    });
    if (response.status === 401) signalApiAuthRequired();
    if (!response.ok) throw new ApiError(failed(response), response.status);
    return URL.createObjectURL(await response.blob());
  },
  artifacts: (params: { archived?: boolean; conversation_id?: string; q?: string } = {}) => {
    const query = new URLSearchParams();
    if (params.q?.trim()) query.set("q", params.q.trim());
    if (params.archived) query.set("archived", "true");
    if (params.conversation_id) query.set("conversation_id", params.conversation_id);
    const suffix = query.toString();
    return request<{ artifacts: ArtifactSummary[]; wiki?: ArtifactWiki }>(`/artifacts${suffix ? `?${suffix}` : ""}`);
  },
  artifactSettings: () => request<ArtifactSettingsView>("/artifacts/settings"),
  webResearch: (scope?: SettingScope) => request<WebResearchSettings>("/research/settings", scopedInit(scope)),
  configureWebResearch: (changes: Partial<WebResearchSettings["settings"]>, scope?: SettingScope) =>
    request<WebResearchSettings>("/research/settings", scopedWrite(changes, scope)),
  webSearchWorkspace: () =>
    request<WebSearchWorkspace>("/research/workspace", { headers: { "x-pheasant-knowledge-base": "" } }),
  configureWebSearchWorkspace: (changes: Partial<WebSearchWorkspace["settings"]> & { reset?: string[] }) =>
    request<WebSearchWorkspace>("/research/workspace", {
      method: "PUT",
      headers: { "content-type": "application/json", "x-pheasant-knowledge-base": "" },
      body: JSON.stringify(changes),
    }),
  exaCalls: (params: ExaCallsQuery = {}) =>
    request<ExaCallsPage>(`/research/exa/calls${qs({ ...params })}`, { headers: { "x-pheasant-knowledge-base": "" } }),
  previewExaWebset: (webset_id: string) =>
    request<ExaWebsetPreview>("/sources/exa-websets/preview", { method: "POST", body: JSON.stringify({ webset_id }) }),
  linkExaWebset: (body: { name: string; webset_id: string; table_name?: string | null }) =>
    request<ExaWebsetLinked>("/sources/exa-websets", { method: "POST", body: JSON.stringify(body) }),
  exaSpend: (days = 30) =>
    request<ExaSpend>(`/research/exa/spend${qs({ days })}`, { headers: { "x-pheasant-knowledge-base": "" } }),
  settingScopes: (knowledgeBase?: string | null) =>
    request<SettingScopes>(`/settings/scopes${qs({ knowledge_base: knowledgeBase ?? undefined })}`, {
      headers: { "x-pheasant-knowledge-base": "" },
    }),
  conflicts: (params: { status?: "open" | "resolved" | "all"; limit?: number; offset?: number } = {}) =>
    request<ConflictPage>(`/conflicts${qs(params)}`),
  resolveConflict: (id: string, body: { action: "prefer" | "archive" | "dismiss"; side?: "a" | "b"; note?: string }) =>
    request<EvidenceConflict>(`/conflicts/${encodeURIComponent(id)}/resolve`, { method: "POST", body: JSON.stringify(body) }),
  guardPolicy: (scope?: SettingScope) => request<GuardPolicy>("/guard/policy", scopedInit(scope)),
  configureGuard: (changes: Partial<Pick<GuardPolicy, "enabled" | "actions" | "disabled" | "business_contact_exception">>, scope?: SettingScope) =>
    request<GuardPolicy>("/guard/policy", scopedWrite(changes, scope)),
  guardFindings: (params: { status?: string; category?: string; exception?: boolean; limit?: number; offset?: number } = {}) =>
    request<GuardFindingPage>(`/guard/findings${qs(params)}`),
  resolveGuardFinding: (body: { source_name: string; path: string; action: "release" | "dismiss" | "erase"; note?: string }) =>
    request<Record<string, unknown>>("/guard/findings/resolve", { method: "POST", body: JSON.stringify(body) }),
  scanForSensitive: (body: { source_name?: string; offset?: number; limit?: number } = {}) =>
    request<Record<string, unknown>>("/guard/scan", { method: "POST", body: JSON.stringify(body) }),
  answerReuse: (scope?: SettingScope) => request<AnswerReuseSettings>("/assistant/reuse/settings", scopedInit(scope)),
  configureAnswerReuse: (changes: Partial<Pick<AnswerReuseSettings, "mode" | "ttl_seconds">>, scope?: SettingScope) =>
    request<AnswerReuseSettings>("/assistant/reuse/settings", scopedWrite(changes, scope)),
  clearAnswerReuse: () => request<{ knowledge_base: string; cleared: number }>("/assistant/reuse", { method: "DELETE" }),
  configureArtifacts: (changes: Partial<ArtifactSettings>) =>
    request<ArtifactSettingsView>("/artifacts/settings", { method: "PUT", body: JSON.stringify(changes) }),
  artifactsBulk: (action: "delete" | "archive" | "restore", ids: string[]) =>
    request<Record<string, unknown>>(`/artifacts/${action}`, { method: "POST", body: JSON.stringify({ ids }) }),
  artifact: (id: string, recheck = false) => request<Artifact>(`/artifacts/${encodeURIComponent(id)}${recheck ? "?recheck=true" : ""}`),
  gaps: (params: { status?: string; cause?: string; sort?: string; limit?: number; offset?: number } = {}) =>
    request<KnowledgeGapList>(`/gaps${qs(params)}`),
  gap: (id: string) => request<KnowledgeGapDetail>(`/gaps/${encodeURIComponent(id)}`),
  gapAction: (
    id: string,
    body: { action: string; owner?: string; reason?: string; target?: string; text?: string; candidate_id?: string; note?: string },
  ) =>
    request<{ action: string; result: Record<string, unknown>; gap: KnowledgeGapDetail }>(
      `/gaps/${encodeURIComponent(id)}/actions`,
      { method: "POST", body: JSON.stringify(body) },
    ),
  recheckGap: (id: string) =>
    request<{ closed: boolean; document: { source?: string; path?: string } | null; gap: KnowledgeGapDetail }>(
      `/gaps/${encodeURIComponent(id)}/recheck`,
      { method: "POST" },
    ),
  markUnanswered: (interactionId: string, body: { question: string; session_id?: string; reason?: string }) =>
    request<{ recorded: boolean; feedback_id: string; gap: KnowledgeGap | null; new_gap?: boolean; web_pages?: { left_out: string[]; still_used: string[] } }>(
      `/interactions/${encodeURIComponent(interactionId)}/feedback`,
      { method: "POST", body: JSON.stringify({ verdict: "not_answered", ...body }) },
    ),
  saveArtifact: (body: {
    answer_id?: string;
    title?: string;
    markdown?: string;
    kind?: string;
    conversation_id?: string;
    turns?: { question: string; answer: unknown; answer_id?: string; visual?: unknown }[];
    visual?: unknown;
    citations?: unknown[];
  }, headers?: HeadersInit) =>
    request<Artifact & { visibility?: VisibilityToken }>("/artifacts", { method: "POST", headers, body: JSON.stringify(body) }),
  watch: (body: { question?: string; answer_id?: string; artifact_id?: string; conversation_id?: string | null }) =>
    request<Watch>("/watches", { method: "POST", body: JSON.stringify(body) }),
  watches: (state?: "active" | "paused") =>
    request<WatchList>(`/watches${state ? `?state=${state}` : ""}`),
  watchChanges: (id: string) => request<WatchChanges>(`/watches/${encodeURIComponent(id)}/changes`),
  updateWatch: (id: string, changes: { state?: "active" | "paused"; seen?: boolean }) =>
    request<Watch>(`/watches/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(changes) }),
  unwatch: (id: string) =>
    request<{ status: string; unwatched: string[] }>(`/watches/${encodeURIComponent(id)}`, { method: "DELETE" }),
  watchNotices: () => request<{ notices: WatchNotice[]; unread: number }>("/watches/notices"),
  readWatchNotices: (ids?: string[]) =>
    request<{ unread: number }>("/watches/notices/read", { method: "POST", body: JSON.stringify(ids ? { ids } : {}) }),
  verifyWatch: (id: string, days: number | null) =>
    request<{ artifact_id: string; verification: Verification }>(`/watches/${encodeURIComponent(id)}/verify`, {
      method: "POST",
      body: JSON.stringify({ days }),
    }),
  unverifyWatch: (id: string) =>
    request<{ removed: boolean }>(`/watches/${encodeURIComponent(id)}/verify`, { method: "DELETE" }),
  audit: (filters: AuditFilters, before?: string) =>
    request<AuditPage>(`/audit${qs({ ...filters, before, limit: 100 })}`),
  downloadAudit: (filters: AuditFilters, format: "csv" | "jsonl") =>
    saveDownload(`/audit/export${qs({ ...filters, format })}`, `audit-events.${format}`),
  knowledgeBaseMembers: (kb: string) =>
    request<{ knowledge_base: string; visibility: string; members: KnowledgeBaseMember[]; count: number }>(
      `/knowledge-bases/${encodeURIComponent(kb)}/members`,
    ),
  addKnowledgeBaseMember: (kb: string, member: string) =>
    request<KnowledgeBaseMember>(`/knowledge-bases/${encodeURIComponent(kb)}/members`, {
      method: "POST",
      body: JSON.stringify({ member }),
    }),
  removeKnowledgeBaseMember: (kb: string, member: string) =>
    request<{ removed: boolean }>(
      `/knowledge-bases/${encodeURIComponent(kb)}/members/${encodeURIComponent(member)}`,
      { method: "DELETE" },
    ),
  setSourceOwner: (name: string, owner: string | null) =>
    request<{ source: string; owner: string | null }>(`/sources/${encodeURIComponent(name)}/owner`, {
      method: "PUT",
      body: JSON.stringify({ owner }),
    }),
  refreshSourcePermissions: (name: string) =>
    request<{ source: string; job_id?: string; status?: string }>(
      `/sources/${encodeURIComponent(name)}/permissions/refresh`,
      { method: "POST" },
    ),
  deleteArtifact: (id: string) =>
    request<{ deleted: string; visibility?: VisibilityToken }>(`/artifacts/${encodeURIComponent(id)}`, { method: "DELETE" }),
  artifactDocument: async (
    id: string,
    options: { file?: string | null; mode?: "code" | "preview"; theme?: "light" | "dark" } = {},
  ): Promise<string> => {
    const response = await fetch(
      `${API_BASE}/artifacts/${encodeURIComponent(id)}/view${qs({
        file: options.file ?? undefined,
        mode: options.mode,
        theme: options.theme,
      })}`,
      { headers: requestHeaders() },
    );
    if (response.status === 401) signalApiAuthRequired();
    if (!response.ok) throw new ApiError(failed(response), response.status);
    return response.text();
  },
  downloadSourceExport: async (
    source: string,
    options: { format: "zip" | "jsonl" | "parquet"; includeChunks?: boolean; path?: string },
    onPart?: (part: { filename: string; documents: number; total: number; done: number }) => void,
  ): Promise<{ files: string[]; documents: number }> => {
    const files: string[] = [];
    let offset: number | null = 0;
    let done = 0;
    while (offset !== null) {
      const response = await fetch(
        `${API_BASE}/sources/${encodeURIComponent(source)}/export${qs({
          format: options.format,
          offset,
          include_chunks: options.includeChunks ? "true" : undefined,
          path_prefix: options.path || undefined,
          download: "true",
        })}`,
        { headers: requestHeaders() },
      );
      if (response.status === 401) signalApiAuthRequired();
      if (!response.ok) {
        const detail = await response.json().then((body) => body?.detail).catch(() => null);
        throw new ApiError(detail ? String(detail) : failed(response), response.status);
      }
      const disposition = response.headers.get("content-disposition") ?? "";
      const name = /filename="([^"]+)"/.exec(disposition)?.[1] ?? `${source}.${options.format}`;
      const documents = Number(response.headers.get("x-pheasant-documents") ?? 0);
      const total = Number(response.headers.get("x-pheasant-total") ?? 0);
      const next = response.headers.get("x-pheasant-next-offset");
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = name;
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);
      files.push(name);
      done += documents;
      onPart?.({ filename: name, documents, total, done });
      offset = next === null ? null : Number(next);
    }
    return { files, documents: done };
  },
  startSourceExport: (
    source: string,
    options: { format: "zip" | "jsonl" | "parquet"; includeChunks?: boolean; path?: string },
  ) =>
    request<ExportJobStart>(`/sources/${encodeURIComponent(source)}/exports`, {
      method: "POST",
      body: JSON.stringify({
        format: options.format,
        include_chunks: Boolean(options.includeChunks),
        path_prefix: options.path || null,
      }),
    }),
  downloadJobFile: async (jobId: string, part: number, fallbackName: string): Promise<string> => {
    const response = await fetch(
      `${API_BASE}/jobs/${encodeURIComponent(jobId)}/download${qs({ part })}`,
      { headers: requestHeaders(undefined, false) },
    );
    if (response.status === 401) signalApiAuthRequired();
    if (!response.ok) {
      const detail = await response.json().then((body) => body?.detail).catch(() => null);
      throw new ApiError(detail ? String(detail) : failed(response), response.status);
    }
    const disposition = response.headers.get("content-disposition") ?? "";
    const name =
      /filename\*=utf-8''([^;]+)/i.exec(disposition)?.[1] ??
      /filename="?([^";]+)"?/.exec(disposition)?.[1] ??
      fallbackName;
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = decodeURIComponent(name);
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10_000);
    return link.download;
  },
  downloadArtifact: async (
    id: string,
    options: { format?: string; file?: string | null } = {},
  ): Promise<void> => {
    const response = await fetch(
      `${API_BASE}/artifacts/${encodeURIComponent(id)}/export${qs({
        format: options.format,
        file: options.file ?? undefined,
      })}`,
      { headers: requestHeaders() },
    );
    if (response.status === 401) signalApiAuthRequired();
    if (!response.ok) throw new ApiError(failed(response), response.status);
    const disposition = response.headers.get("content-disposition") ?? "";
    const name = /filename="([^"]+)"/.exec(disposition)?.[1] ?? "artifact";
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = name;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10_000);
  },
  mediaBase64: async (nodeId: string): Promise<{ data: string; mimeType: string }> => {
    const response = await fetch(`${API_BASE}/media${qs({ node_id: nodeId })}`, {
      headers: requestHeaders(),
    });
    if (response.status === 401) signalApiAuthRequired();
    if (!response.ok) throw new ApiError(failed(response), response.status);
    const blob = await response.blob();
    const dataUrl = await new Promise<string>((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.onerror = () => reject(reader.error ?? new Error("could not read the image"));
      reader.readAsDataURL(blob);
    });
    return { data: dataUrl.slice(dataUrl.indexOf(",") + 1), mimeType: blob.type || "image/png" };
  },
  browse: (options: { source?: string | null; path?: string; offset?: number; limit?: number }) =>
    request<BrowseResponse>(
      `/documents/tree${qs({
        source_name: options.source ?? undefined,
        path: options.path || undefined,
        offset: options.offset || undefined,
        limit: options.limit,
      })}`,
    ),
  pipelines: () => request<PipelineList>("/sync/pipelines"),
  pipeline: (name: string) => request<PipelineDetail>(`/sync/pipelines/${encodeURIComponent(name)}`),
  configurePipeline: (name: string, settings: Partial<PipelineSettings>, syncNow = false) =>
    request<PipelineDetail>(`/sync/pipelines/${encodeURIComponent(name)}`, {
      method: "PATCH",
      body: JSON.stringify({ ...settings, sync_now: syncNow }),
    }),
  setPipelineDefaults: (seconds: number | null) =>
    request<PipelineDefaults>("/sync/pipelines/defaults", {
      method: "PUT",
      body: JSON.stringify({ default_source_interval_seconds: seconds }),
    }),
  deletePipelineSchedule: (name: string) =>
    request<PipelineDetail>(`/sync/pipelines/${encodeURIComponent(name)}/schedule`, { method: "DELETE" }),
  deletePipeline: (name: string) =>
    request<PipelineDetail>(`/sync/pipelines/${encodeURIComponent(name)}`, { method: "DELETE" }),
  restorePipeline: (name: string) =>
    request<PipelineDetail>(`/sync/pipelines/${encodeURIComponent(name)}/restore`, { method: "POST" }),
  pipelineDocuments: (name: string, options: { state?: string; pathContains?: string; offset?: number; limit?: number }) =>
    request<LedgerPage>(
      `/sync/pipelines/${encodeURIComponent(name)}/documents${qs({
        state: options.state,
        path_contains: options.pathContains || undefined,
        offset: options.offset,
        limit: options.limit,
      })}`,
    ),
  pipelineDocument: (name: string, path: string) =>
    request<LedgerDetail>(`/sync/pipelines/${encodeURIComponent(name)}/documents/detail${qs({ path })}`),
  recheckDocuments: (name: string, paths: string[], when: "now" | "tonight" = "now") =>
    request<{ marked_due: number; due_at: string | null }>(
      `/sync/pipelines/${encodeURIComponent(name)}/documents/recheck`,
      { method: "POST", body: JSON.stringify({ paths, when }) },
    ),
  ingestMonitor: () => request<IngestMonitor>("/ingest/monitor"),
  entity: (params: { id?: string; name?: string }) => request<EntityCard>(`/entities${qs(params)}`),
  liveSources: () => request<LiveSourceList>("/live-sources"),
  registerLiveSource: (body: {
    name: string;
    endpoint: string;
    key?: string | null;
    connection?: string | null;
    description?: string | null;
    live?: Record<string, unknown>;
  }) => request<{ source: LiveSourceRow }>("/live-sources", { method: "POST", body: JSON.stringify(body) }),
  updateLiveSettings: (changes: { enabled?: boolean; default?: "include" | "exclude" }) =>
    request<Record<string, unknown>>("/live-sources/settings", { method: "PUT", body: JSON.stringify(changes) }),
  keepLiveItem: (name: string, itemId: string) =>
    request<{ kept: { item_id: string; title?: string }; relative_path: string; source: string }>(
      `/live-sources/${encodeURIComponent(name)}/keep`,
      { method: "POST", body: JSON.stringify({ item_id: itemId }) },
    ),
  editSourceUrls: (name: string, change: { add?: string[]; remove?: string[] }) =>
    request<{ status: string; urls: string[] }>(`/sources/${encodeURIComponent(name)}/urls`, {
      method: "POST",
      body: JSON.stringify(change),
    }),
  archiveDocuments: (documents: string[]) =>
    request<ArchiveResult>("/documents/archive", { method: "POST", body: JSON.stringify({ documents }) }),
  archiveFolders: (folders: string[]) =>
    request<ArchiveResult>("/documents/archive", { method: "POST", body: JSON.stringify({ folders }) }),
  reinstateDocuments: (documents: string[]) =>
    request<ArchiveResult>("/documents/reinstate", { method: "POST", body: JSON.stringify({ documents }) }),
  archivedDocuments: (options: { source?: string | null; pathPrefix?: string | null }) =>
    request<ArchivedListing>(
      `/documents/archived${qs({
        source_name: options.source ?? undefined,
        path_prefix: options.pathPrefix || undefined,
      })}`,
    ),
  documentContent: (options: { source?: string | null; path: string; chunkId?: string | null; asOf?: string | null; knowledgeBase?: string }) =>
    request<DocumentContent>(
      `/documents/content${qs({
        path: options.path,
        source_name: options.source ?? undefined,
        chunk_id: options.chunkId ?? undefined,
        as_of: options.asOf ?? undefined,
      })}`,
      inKnowledgeBase(options.knowledgeBase),
    ),
  documentVersions: (options: { source: string; path: string }) =>
    request<DocumentVersions>(`/documents/versions${qs({ path: options.path, source_name: options.source })}`),
  addPastPages: (source: string, body: { as_of: string; documents?: string[]; dry_run?: boolean }) =>
    request<PastPages>(`/sources/${encodeURIComponent(source)}/past-pages`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  documentRawObjectUrl: async (options: {
    source?: string | null;
    path: string;
    mimeType: string;
    asOf?: string | null;
    knowledgeBase?: string;
  }): Promise<string> => {
    const response = await fetch(
      `${API_BASE}/documents/raw${qs({ path: options.path, source_name: options.source ?? undefined, as_of: options.asOf ?? undefined })}`,
      { headers: requestHeaders(inKnowledgeBase(options.knowledgeBase).headers) },
    );
    if (response.status === 401) signalApiAuthRequired();
    if (!response.ok) throw new ApiError(failed(response), response.status);
    const bytes = await response.arrayBuffer();
    return URL.createObjectURL(new Blob([bytes], { type: options.mimeType }));
  },
  documentRawSource: (options: { source?: string | null; path: string; asOf?: string | null; knowledgeBase?: string }) => ({
    url: new URL(
      `${API_BASE}/documents/raw${qs({ path: options.path, source_name: options.source ?? undefined, as_of: options.asOf ?? undefined })}`,
      window.location.href,
    ).href,
    headers: Object.fromEntries(requestHeaders(inKnowledgeBase(options.knowledgeBase).headers, false).entries()),
  }),
  documentPageHtml: async (options: { source?: string | null; path: string; asOf?: string | null; knowledgeBase?: string }): Promise<string> => {
    const response = await fetch(
      `${API_BASE}/documents/page${qs({ path: options.path, source_name: options.source ?? undefined, as_of: options.asOf ?? undefined })}`,
      { headers: requestHeaders(inKnowledgeBase(options.knowledgeBase).headers) },
    );
    if (response.status === 401) signalApiAuthRequired();
    if (!response.ok) throw new ApiError(failed(response), response.status);
    return new TextDecoder("utf-8").decode(await response.arrayBuffer());
  },
  knowledgeView: async (): Promise<string> => {
    const response = await fetch(`${API_BASE}/assistant/apps/knowledge-view`, {
      headers: requestHeaders(),
    });
    if (!response.ok) throw new ApiError(failed(response), response.status);
    return response.text();
  },

  embeddings: () => request<EmbeddingsStatus>("/search/embeddings"),
  updateEmbeddings: (body: {
    enabled?: boolean;
    provider?: string;
    model?: string;
    base_url?: string;
    api_key_env?: string;
    dimensions?: number | null;
    batch_size?: number;
    store_provider?: string;
    persist?: boolean;
    reindex?: boolean;
  }) =>
    request<EmbeddingsStatus>("/search/embeddings", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  rebuildVectors: (dropExisting = false) =>
    request<EmbeddingsStatus>(`/search/embeddings/reindex${qs({ drop_existing: dropExisting })}`, {
      method: "POST",
    }),

  mcpInfo: () => request<McpInfo>("/mcp/info"),

  authConfig: () => request<AuthConfig>("/auth/config"),
  uiTelemetry: (events: unknown[]) => request<void>("/telemetry/ui", { method: "POST", body: JSON.stringify({ events }) }),
  me: () => request<AuthIdentity>("/auth/me"),
  signOut: () => request<{ signed_out: boolean }>("/auth/logout", { method: "POST" }),
  personalKeys: () => request<{ keys: PersonalKey[] }>("/auth/keys"),
  createPersonalKey: (body: { name: string; days?: number; role?: string }) =>
    request<PersonalKey & { key: string }>("/auth/keys", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  revokePersonalKey: (id: string) =>
    request<{ revoked: boolean }>(`/auth/keys/${encodeURIComponent(id)}`, { method: "DELETE" }),

  getConfig: () => request<ConfigResponse>("/config"),
  putConfig: (body: { config?: Record<string, unknown>; yaml_text?: string }) =>
    request<{ status: string; restart_required: boolean }>("/config", {
      method: "PUT",
      body: JSON.stringify(body),
    }),

  uploadDocuments: async (files: File[], sourceName = "uploads", knowledgeBase = getActiveKnowledgeBase()): Promise<UploadResponse> => {
    const form = new FormData();
    for (const file of files) form.append("files", file, uploadPath(file));
    form.append("source_name", sourceName);
    form.append("knowledge_base", knowledgeBase);
    form.append("sync_now", "true");
    form.append("wait", "false");
    const response = await fetch(`${API_BASE}/sources/upload`, {
      method: "POST",
      headers: requestHeaders({ "x-pheasant-knowledge-base": knowledgeBase }, false),
      body: form,
    });
    if (response.status === 401) signalApiAuthRequired();
    if (!response.ok) {
      let detail = failed(response);
      try {
        detail = errorDetail(await response.json(), detail);
      } catch {
      }
      throw new Error(detail);
    }
    return (await response.json()) as UploadResponse;
  },

  uploadInBackground: (
    files: File[],
    sourceName: string,
    onProgress: (loaded: number, total: number) => void,
    knowledgeBase = getActiveKnowledgeBase(),
  ): Promise<UploadAccepted> =>
    new Promise((resolve, reject) => {
      const form = new FormData();
      for (const file of files) form.append("files", file, uploadPath(file));
      form.append("source_name", sourceName);
      form.append("knowledge_base", knowledgeBase);
      form.append("sync_now", "true");
      form.append("background", "true");
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${API_BASE}/sources/upload`);
      requestHeaders({ "x-pheasant-knowledge-base": knowledgeBase }, false).forEach((value, key) => xhr.setRequestHeader(key, value));
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) onProgress(event.loaded, event.total);
      };
      xhr.onload = () => {
        if (xhr.status === 401) signalApiAuthRequired();
        let body: unknown = null;
        try {
          body = JSON.parse(xhr.responseText);
        } catch {
        }
        if (xhr.status >= 200 && xhr.status < 300) resolve(body as UploadAccepted);
        else reject(new Error(errorDetail(body, `${xhr.status} ${xhr.statusText}`)));
      };
      xhr.onerror = () => reject(new Error("The upload could not reach the server."));
      xhr.send(form);
    }),

  waitVisible: (token: string, timeoutSeconds = 10, knowledgeBase = getActiveKnowledgeBase()) =>
    request<VisibilityAnswer>(`/visibility/wait${qs({ token, timeout_seconds: timeoutSeconds })}`,
      { headers: { "x-pheasant-knowledge-base": knowledgeBase } }),

  hostPath: (path: string) => request<HostPathReport>(`/fs/host-path${qs({ path })}`),

  jobs: (activeOnly = false) =>
    request<{ jobs: JobRecord[]; active_count: number }>(`/jobs${qs({ active: activeOnly })}`),
  job: (jobId: string, knowledgeBase = getActiveKnowledgeBase()) =>
    request<JobRecord>(`/jobs/${encodeURIComponent(jobId)}`, { headers: { "x-pheasant-knowledge-base": knowledgeBase } }),
  clearJob: (jobId: string) =>
    request<{ cleared: number }>(`/jobs/${encodeURIComponent(jobId)}`, { method: "DELETE" }),
  clearJobs: () => request<{ cleared: number }>("/jobs", { method: "DELETE" }),
  clearExtensionActivity: (itemId?: string) =>
    request<{ cleared: number }>(`/activity/extensions${qs({ item_id: itemId })}`, { method: "DELETE" }),

  retrieval: () => request<RetrievalResponse>("/assistant/retrieval"),
  updateRetrieval: (body: Partial<RetrievalSettings> & { persist?: boolean }) =>
    request<RetrievalResponse & { changed: string[]; wrote_config: boolean }>(
      "/assistant/retrieval",
      { method: "PUT", body: JSON.stringify(body) },
    ),

  configSections: () => request<{ sections: ConfigSection[] }>("/config/sections"),
  patchConfigSection: (section: string, values: Record<string, unknown>, persist = true) =>
    request<ConfigSectionResult>(`/config/section/${encodeURIComponent(section)}`, {
      method: "PATCH",
      body: JSON.stringify({ values, persist }),
    }),
  knowledgeBase: () => request<KnowledgeBaseInfo>("/knowledge-base"),
  updateKnowledgeBase: (body: { name?: string; description?: string; persist?: boolean }) =>
    request<KnowledgeBaseUpdate>("/knowledge-base", {
      method: "PUT",
      body: JSON.stringify(body),
    }),

  graphDiagnostics: (top = 20) =>
    request<GraphDiagnostics>(`/graph/diagnostics${qs({ top })}`),
  graphPath: (source: string, target: string, maxDepth = 8) =>
    request<GraphPath>(`/graph/path${qs({ source, target, max_depth: maxDepth })}`),

  evaluationStatus: (runId?: string) =>
    request<EvaluationStatus>(`/evaluation/status${qs({ run: runId })}`),
  evaluationRun: (body: { mode?: string; as_of?: string | null; force?: boolean } = {}) =>
    request<{ job_id: string; status: string; mode: string }>("/evaluation/run", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  evaluationReport: (runId?: string) =>
    request<EvaluationReport>(`/evaluation/report${qs({ run: runId })}`),
  deleteEvaluationRun: (runId: string) =>
    request<{ deleted: string }>(`/evaluation/runs/${encodeURIComponent(runId)}`, { method: "DELETE" }),
  evaluationRuns: (limit = 20) =>
    request<{ runs: EvaluationRunSummary[] }>(`/evaluation/runs${qs({ limit })}`),
  evaluationCohorts: (limit = 20) =>
    request<{ cohorts: EvaluationCohortSummary[] }>(`/evaluation/cohorts${qs({ limit })}`),
  evaluationTrend: (params: { metric?: string; cohort?: string; variant?: string } = {}) =>
    request<{
      metric_id: string;
      cohort: string;
      variant: string;
      points: EvaluationTrendPoint[];
    }>(`/evaluation/trend${qs(params)}`),
  evaluationMetrics: (
    params: { run?: string; metric?: string; cohort?: string; variant?: string } = {},
  ) =>
    request<{
      run_id: string;
      results: {
        metric_id: string;
        variant_id: string | null;
        query_id: string | null;
        value: number | null;
        status: string;
        cohort_name: string | null;
        cohort_purpose: string | null;
        result: EvaluationMetricResult | null;
      }[];
    }>(`/evaluation/metrics${qs(params)}`),
  evaluationTaxonomy: () =>
    request<{
      events: EvaluationTaxonomyEvent[];
      defaults: Record<string, boolean>;
    }>("/evaluation/taxonomy"),

  tuningStatus: (experiment?: string) =>
    request<TuningStatus>(`/tuning/status${qs({ experiment })}`),
  tuningRun: (body: { force?: boolean; apply?: boolean; diagnose_only?: boolean } = {}) =>
    request<{ job_id: string; status: string }>("/tuning/run", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  tuningReport: (experiment?: string) =>
    request<TuningReport>(`/tuning/report${qs({ experiment })}`),
  tuningExperiments: (limit = 20) =>
    request<{ experiments: TuningExperimentSummary[] }>(`/tuning/experiments${qs({ limit })}`),
  tuningParameters: () => request<TuningParameters>("/tuning/parameters"),
  tuningBundles: (limit = 20) =>
    request<{ bundles: TuningBundle[] }>(`/tuning/bundles${qs({ limit })}`),
  tuningApply: (bundleId: string) =>
    request<{ applied: boolean; bundle: TuningBundle }>("/tuning/bundles/apply", {
      method: "POST",
      body: JSON.stringify({ bundle_id: bundleId, applied_by: "ui" }),
    }),
  tuningRollback: (to = "base") =>
    request<{ reverted: boolean; bundle: TuningBundle | null; to: string }>(
      "/tuning/bundles/rollback",
      { method: "POST", body: JSON.stringify({ to }) },
    ),
  tuningTrials: (experiment?: string) =>
    request<TuningTrials>(`/tuning/trials${qs({ experiment })}`),
  tuningHealth: (since?: string) => request<TuningHealth>(`/tuning/health${qs({ since })}`),
  tuningCancel: (experimentId?: string) =>
    request<{ cancelled: boolean; experiment_id: string }>("/tuning/cancel", {
      method: "POST",
      body: JSON.stringify({ experiment_id: experimentId, requested_by: "ui" }),
    }),
  tuningPin: (pinned: string[]) =>
    request<{ pinned: string[]; persisted: boolean }>("/tuning/pinned", {
      method: "PATCH",
      body: JSON.stringify({ pinned }),
    }),
  saveRetrievalBaseline: (name: string) =>
    request<{name: string; bundle_id: string; revision_id: string}>(
      `/tuning/baselines/${encodeURIComponent(name)}`, { method: "POST" },
    ),
  tuningGlossary: () => request<TuningGlossary>("/tuning/glossary"),
  tuningObjectives: () => request<TuningObjectives>("/tuning/objectives"),
  tuningLineage: () => request<TuningLineage>("/tuning/lineage"),
  tuningPrune: (experimentId: string) =>
    request<{ pruned: string; removed: Record<string, number> }>(
      `/tuning/experiments/${encodeURIComponent(experimentId)}`,
      { method: "DELETE" },
    ),
};

export { API_BASE };
