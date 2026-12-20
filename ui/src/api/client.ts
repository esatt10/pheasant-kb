import type { VisibilityToken } from "../activity/receipt";
import { browserTraceparent } from "../telemetry";
import type {
  EntityCard,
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
  MemoryConsolidateResponse,
  MemoryCandidateEvidence,
  MemoryCandidateListResponse,
  MemoryListResponse,
  MemoryWriteResponse,
  AssistantStatus,
  CancelSyncResult,
  VoiceSession,
  VoiceStatus,
  AnswerDepth,
  AttachResult,
  ChatAnswer,
  ConfirmResult,
  SuggestedQuestion,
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
  NodeLinkGraph,
  Overview,
  QuickAddResponse,
  ConnectionCheck,
  ConnectionRecord,
  ConnectionsResponse,
  SearchMode,
  SearchResponse,
  SourceRecord,
  SourceTypeCatalog,
  SourceWritePayload,
  SyncResult,
  TaxonomyResponse,
  WorkflowCatalog,
  IndexQueueStatus,
  IndexingTimings,
  ReadyStatus,
  RegionStatus,
  InventoryPage,
  InventoryListingPage,
  BrowseResponse,
  DocumentContent,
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
  GuardPolicy,
  GuardFindingPage,
  SettingScopes,
  AnswerReuseSettings,
  ConflictPage,
  EvidenceConflict,
  ArtifactSummary,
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

// The standalone UI and Vite dev server call `/api/*`, which their proxy
// forwards to pheasant. The single-container image explicitly builds with an
// empty base because it serves the UI and API from the same origin.
const API_BASE = import.meta.env.VITE_PHEASANT_API_BASE ?? "/api";
/** The API prefix, for an extension that must send a multipart body itself. */
export const apiBase = (): string => API_BASE;

const API_TOKEN_KEY = "pheasant.api.token";
const API_AUTH_REQUIRED_EVENT = "pheasant:api-auth-required";
const API_AUTH_CHANGED_EVENT = "pheasant:api-auth-changed";
const ACCESS_SUSPENDED_EVENT = "pheasant:access-suspended";

/**
 * The fleet's front-door token belongs to the browser session, not durable
 * storage. The UI cannot read a container environment variable, and baking a
 * shared bearer secret into the bundle would expose it to every visitor.
 */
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
    /* session storage may be unavailable */
  }
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(API_AUTH_CHANGED_EVENT));
  }
}

const KNOWLEDGE_BASE_KEY = "pheasant.knowledge-base";
const KNOWLEDGE_BASE_CHANGED_EVENT = "pheasant:knowledge-base-changed";

/**
 * The knowledge base this browser works in, when it is not the region's own.
 * Every request carries it as `X-Pheasant-Knowledge-Base`, which the server
 * binds for the request (`api/knowledge_base_routes.py`), so no page needs to
 * know which knowledge base it is showing. Kept per browser, not per tab: a
 * reload lands where the person left off.
 */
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
    /* local storage may be unavailable */
  }
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(KNOWLEDGE_BASE_CHANGED_EVENT));
  }
}

export function onKnowledgeBaseChanged(listener: () => void): () => void {
  window.addEventListener(KNOWLEDGE_BASE_CHANGED_EVENT, listener);
  return () => window.removeEventListener(KNOWLEDGE_BASE_CHANGED_EVENT, listener);
}

/**
 * A browser sign-in comes back as `#pheasant_session=<credential>` (the
 * fragment never reaches a server log or a Referer). Adopt it as this tab's
 * bearer, exactly like a pasted token, and drop it from the address bar.
 */
export function adoptSignInSession(): boolean {
  if (typeof window === "undefined") return false;
  const match = /(?:^#|&)pheasant_session=([^&]+)/.exec(window.location.hash);
  if (!match) return false;
  setApiToken(decodeURIComponent(match[1]));
  window.history.replaceState(null, "", window.location.pathname + window.location.search);
  return true;
}

/** What a client may know before it holds a credential (`GET /auth/config`). */
export interface AuthConfig {
  telemetry?: { ui_enabled: boolean; sample_ratio: number };
  shared_token: boolean;
  entra: boolean;
  login_url: string | null;
}

/** Who this tab's credential names, and how it was proven (`GET /auth/me`). */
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

/** The kill switch refused this tab (`ACCESS_SUSPENDED`): the listener gets
 * the region's own sentence, which carries the operator's reason. */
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

function signalApiAuthRequired(): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(API_AUTH_REQUIRED_EVENT));
  }
}

/** The conversation under way, sent as `x-pheasant-session` with every
 * request but a background poll (`state/session.tsx` keeps it current). */
let activeConversation: string | null = null;

export function setActiveConversation(id: string | null): void {
  activeConversation = id || null;
}

/** Reads the app repeats on a timer. Marked `x-pheasant-poll` so the ledger
 * samples them rather than recording each one, and never given the
 * conversation: a poll is not something the person asked. */
const POLLED_PATHS = new Set([
  "/activity",
  "/activity/stream",
  "/jobs",
  "/queue",
  "/indexing/timings",
  "/overview",
  "/knowledge-base/overview",
  "/region/status",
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

export function requestHeaders(initial?: HeadersInit, json = true, poll = false): Headers {
  const headers = new Headers(initial);
  if (json && !headers.has("accept")) headers.set("accept", "application/json");
  if (json && !headers.has("content-type")) headers.set("content-type", "application/json");
  // Kept artifacts and the ledger record the channel: this is the web UI.
  if (!headers.has("x-pheasant-modality")) headers.set("x-pheasant-modality", "ui");
  if (poll) {
    headers.set("x-pheasant-poll", "1");
  } else if (activeConversation && !headers.has("x-pheasant-session")) {
    headers.set("x-pheasant-session", activeConversation);
  }
  const parent = browserTraceparent();
  if (parent && !headers.has("traceparent")) headers.set("traceparent", parent);
  const knowledgeBase = getActiveKnowledgeBase();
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

function numericEnv(value: unknown, fallback: number): number {
  const parsed = Number(value ?? fallback);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : fallback;
}

const GRAPH_NODE_LIMIT = numericEnv(import.meta.env.VITE_PHEASANT_GRAPH_NODE_LIMIT, 1200);
const GRAPH_LINK_LIMIT = numericEnv(import.meta.env.VITE_PHEASANT_GRAPH_LINK_LIMIT, 3600);

/**
 * A failed request, carrying the HTTP status alongside the server's detail.
 *
 * The status matters where two failures read identically as text but mean
 * opposite things to whoever is looking: a 404 on a content-addressed id is
 * "the index moved on from this", a 403 is "this is not yours to read".
 * Callers that only render `String(error)` are unaffected --- `name` stays
 * "Error", so the text is byte-identical to what a plain Error produced.
 */
export class ApiError extends Error {
  readonly status: number;
  /** The service layer's stable refusal code (`REGION_BUSY`, …), when it sent one. */
  readonly code: string | null;
  /** Whether retrying the same call can succeed — `REGION_BUSY` yes, `SNAPSHOT_DRIFTED` no. */
  readonly retryable: boolean;

  constructor(message: string, status: number, code: string | null = null, retryable = false) {
    super(message);
    this.status = status;
    this.code = code;
    this.retryable = retryable;
  }
}

/** The region's own refusal, sent as a stream event: not a lost stream. */
class AnswerRefused extends Error {}

/** A page hidden this long has probably lost its stream; collect the answer. */
const RESUME_AFTER_HIDDEN_MS = 3000;
/** How often a kept answer is asked for, and for how long before giving up. */
const COLLECT_EVERY_MS = 1500;
const COLLECT_FOR_MS = 20 * 60 * 1000;

interface KeptAnswer {
  answer_id: string;
  status: "running" | "answered" | "done" | "failed";
  steps: WorkflowStep[];
  answer: ChatAnswer | null;
  error: string | null;
}

/**
 * Collect an answer the region kept under `answerId` (`GET
 * /assistant/chat/answers/{id}`), reporting the steps a reader has not seen
 * and the text as soon as it exists, until the answer is done. A network
 * error is retried — the phone that dropped the stream may still be
 * reconnecting — and a 404 means the answer is gone.
 */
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
      // A refusal about the request will not change; anything else is the
      // network or a waking region, and is asked again.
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

/** Turn FastAPI's structured validation detail into text a person can act on. */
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

/**
 * Where a setting is read and changed: `undefined` follows the open knowledge
 * base, as every other request does; `{ knowledgeBase: null }` is the
 * workspace (the region's own row, which every knowledge base inherits); a
 * pooled knowledge base's id reads and writes that knowledge base's overrides
 * (`services/setting_scopes.py`).
 */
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
    headers: requestHeaders(initialHeaders, true, isPoll(path, requestInit.method)),
  };
  let requestPath = `${API_BASE}${path}`;
  let response = await fetch(requestPath, fetchInit);
  const isGet = !requestInit.method || requestInit.method.toUpperCase() === "GET";
  // A bundle built for same-origin hosting may be served by a static UI proxy
  // instead. If that proxy returns its SPA shell for an API GET, retry through
  // the conventional /api proxy before surfacing the configuration error.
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
      ? errorDetail(body, `${response.status} ${response.statusText}`)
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
    // The knowledge base this browser remembered was removed (or is not this
    // person's to see): go back to the region's own rather than failing every
    // request until somebody clears local storage.
    if (code === "UNKNOWN_KNOWLEDGE_BASE" && fetchInit.headers.get("x-pheasant-knowledge-base")) {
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

/** Fetch a download with this tab's credential and hand it to the browser to
 * save under the name the server gave it. Returns that name. */
async function saveDownload(path: string, fallback: string): Promise<string> {
  const response = await fetch(`${API_BASE}${path}`, {
    headers: requestHeaders(undefined, false),
  });
  if (response.status === 401) signalApiAuthRequired();
  if (!response.ok) {
    const detail = await response.json().then((body) => body?.detail).catch(() => null);
    throw new ApiError(detail ? String(detail) : `${response.status} ${response.statusText}`, response.status);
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

/** Deliberately export a reviewed Builder composition as one question package. */
export async function downloadQuestionExport(compositionId:string,purpose:"okf"|"training"|"evaluation"):Promise<string> {
  const response=await fetch(`${API_BASE}/builder/question-exports`,{
    method:"POST",
    headers:requestHeaders({"x-pheasant-knowledge-base":""}),
    body:JSON.stringify({composition_id:compositionId,purpose}),
  });
  if(response.status===401)signalApiAuthRequired();
  if(!response.ok){
    const detail=await response.json().then(body=>body?.detail).catch(()=>null);
    throw new ApiError(detail?String(detail):`${response.status} ${response.statusText}`,response.status);
  }
  const disposition=response.headers.get("content-disposition")??"";
  const name=/filename="?([^";]+)"?/.exec(disposition)?.[1]??`qa-${purpose}.zip`;
  const url=URL.createObjectURL(await response.blob());
  const link=document.createElement("a");link.href=url;link.download=name;document.body.append(link);link.click();link.remove();
  setTimeout(()=>URL.revokeObjectURL(url),10_000);
  return name;
}

/** Where each uploaded file sits within the folder it came from. */
const UPLOAD_PATHS = new WeakMap<File, string>();

/** Remember a dropped file's path inside its folder (``acme/metrics/index.md``). */
export function setUploadPath(file: File, path: string): void {
  UPLOAD_PATHS.set(file, path);
}

/**
 * The name an upload is sent under: its path inside the folder it was picked
 * or dropped from, so a collection lands as a tree. An Open Knowledge Format
 * bundle needs that: its `index.md` files and relative links only mean
 * something in place. A loose file is sent under its own name.
 */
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

/** The drill-down's person filter is `person` on the wire: on MCP a parameter
 *  named `principal` is always the caller, so neither surface uses it here. */
function personFilter({ principal, ...rest }: UsageSelection): Record<string, string | undefined> {
  return { ...rest, person: principal };
}

export const api = {
  health: () => request<{ status: string }>("/health"),
  /**
   * `/ready` answers 503 *with a body that says why* (draining, standby, an
   * unreachable store), and that body is the whole point of asking — so this
   * reads it whatever the status, rather than throwing it away as an error.
   */
  ready: async (): Promise<ReadyStatus> => {
    const response = await fetch(`${API_BASE}/ready`, { headers: requestHeaders(undefined, true, true) });
    try {
      return (await response.json()) as ReadyStatus;
    } catch {
      return { status: "not_ready", reason: `${response.status} ${response.statusText}` };
    }
  },
  /**
   * What is still waking after the region scaled up. Read whatever the status
   * code, like `ready`: while the database starts, the wake gate answers the
   * api's own calls with a 503 whose body carries the same status.
   */
  regionStatus: async (): Promise<RegionStatus | null> => {
    const response = await fetch(`${API_BASE}/region/status`, {
      headers: requestHeaders(undefined, true, true),
    });
    if (response.status === 404) return null; // a server that predates it
    // Anything else that is not a status -- the platform's own 503 in the
    // seconds between the wake gate exiting and the server listening -- is an
    // error, so the banner keeps the last status it had rather than vanishing
    // mid-wake and coming back.
    const body = await response.json();
    if (!body || typeof body !== "object" || !("status" in (body.region ?? body))) {
      throw new Error(`no region status (HTTP ${response.status})`);
    }
    return (body.region ?? body) as RegionStatus;
  },
  /** Index-queue tasks: what a `queued` sync is doing before an indexer claims it. */
  indexQueue: () => request<IndexQueueStatus>("/queue"),
  /** How long a change takes to become searchable, per stage and per source. */
  indexingTimings: (hours = 24, recent = 20) =>
    request<IndexingTimings>(`/indexing/timings?hours=${hours}&recent=${recent}`),
  overview: () => request<Overview>("/overview"),

  // Graph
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
  /**
   * The sub-graph within `depth` hops of a node. `limit` caps how many
   * neighbours come back (BFS order, so nearest first) — the canvas asks for
   * far more than the API default, which exists for one-hop lookups.
   */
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

  /**
   * The extracted outline of each document in a source with taxonomy on.
   * Read from the emitted `heading` nodes, so it reflects what was indexed
   * rather than re-parsing the file.
   */
  taxonomy: (options: { source?: string; path?: string } = {}) =>
    request<TaxonomyResponse>(`/taxonomy${qs({ source: options.source, path: options.path })}`),

  // Sources
  sources: () => request<SourceRecord[]>("/sources"),
  /** Every type this deployment accepts — built-ins plus installed plugins. */
  sourceTypes: () => request<SourceTypeCatalog>("/sources/types"),
  /** One-field source creation: a path, URL, glob or connector name. */
  quickAdd: (body: {
    target: string;
    name?: string;
    split?: boolean;
    sync_now?: boolean;
    wait?: boolean;
    /** A connected account the new sources read with. */
    connection?: string;
  }) =>
    request<QuickAddResponse>("/sources/quick-add", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  // Connected accounts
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
  /** `wait: false` (the UI's default for interactive use) returns as soon as the
   * sync is handed to a background thread; poll `sources()` for `syncing`/`sync_error`. */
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
  /** Stop a source's sync, running or still queued; what it indexed is kept.
   * 409 `SYNC_NOT_RUNNING` when there is nothing to stop. */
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

  // Filesystem (allowlist-scoped)
  fsList: (path?: string) => request<FsListing>(`/fs/list${qs({ path })}`),

  // Search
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

  // Administration (`pages/AdminPage.tsx`): access, usage, the fleet.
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
  /** People whose access is withdrawn, and the session limits (security.manage). */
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
  /** Each model's price per million tokens, override and history (operator admin). */
  modelPrices: () => request<ModelPrices>("/models/prices"),
  /** Set or clear prices by catalog id, from now on (operator admin). */
  setModelPrices: (prices: Record<string, Partial<ModelPrice> | null>) =>
    request<ModelPrices>("/models/prices", { method: "PUT", body: JSON.stringify({ prices }) }),
  /** The kill switch and this month's model spend against its limit (Admin). */
  regionControls: () => request<RegionControls>("/region/controls"),
  /** Suspend or restore access, or set the monthly limit (operator admin). */
  setRegionControls: (change: RegionControlsChange) =>
    request<RegionControls>("/region/controls", {
      method: "PUT",
      body: JSON.stringify(change),
    }),
  /** Where the region's telemetry goes, what it records, each extension's (Admin). */
  telemetry: (windowHours = 24) =>
    request<TelemetryStatus>(`/telemetry?window_hours=${encodeURIComponent(windowHours)}`),
  /** Send one test span to a telemetry destination (operator admin). */
  testTelemetry: (destination: string) =>
    request<TelemetryTestResult>("/telemetry/test", {
      method: "POST",
      body: JSON.stringify({ destination }),
    }),
  /** The sessions behind a usage row (Admin), read only when asked for. */
  usageSessions: (
    days: number,
    selection: UsageSelection,
    calls: TraceCalls = "questions",
    match?: string,
  ) =>
    request<UsageSessions>(
      `/usage/sessions${qs({ days, calls, match: match || undefined, ...personFilter(selection) })}`,
    ),
  /** One session's calls, with each answer's steps and a KQL query. */
  usageSession: (session: string, days: number, calls: TraceCalls = "questions", match?: string) =>
    request<UsageSession>(
      `/usage/sessions/${encodeURIComponent(session)}${qs({ days, calls, match: match || undefined })}`,
    ),
  /** Save a selection's ledger rows as JSON lines (Admin). Returns the file name. */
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
  /** Save the Usage tab's measures as a file (Admin): a ZIP of CSVs, or JSON. */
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

  /** The models this region offers, and the default of each kind. */
  models: () => request<ModelCatalog>("/models"),
  saveModelRouting: (configuration: ModelRoutingPolicy) =>
    request<ModelRoutingSettings>("/models/routing", {
      method: "PUT",
      body: JSON.stringify(configuration),
    }),
  /** Switch the region's embedding model (application Admin); re-embeds everything. */
  /** Choose the region's default answering / judgement model (Admin); null restores the deployment's. */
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

  // Assistant (grounded chat)
  assistantStatus: (sessionId?: string | null) =>
    request<AssistantStatus>(`/assistant/status${qs({ session_id: sessionId ?? undefined })}`),
  /** Whether the composer may offer dictation (live transcription). */
  voiceStatus: (sessionId?: string | null) =>
    request<VoiceStatus>(`/assistant/voice${qs({ session_id: sessionId ?? undefined })}`),
  /** A short-lived secret for one dictation; the region's own key never leaves it. */
  voiceSession: (sessionId?: string | null) =>
    request<VoiceSession>("/assistant/voice/session", {
      method: "POST",
      body: JSON.stringify({ session_id: sessionId ?? null }),
    }),
  /** Hand a key to the server for this session only — it is never persisted. */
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
  /** Every question-answering workflow this deployment can run. */
  workflows: () => request<WorkflowCatalog>("/assistant/workflows"),
  /** One page of an inventory listing, from the endpoint the answer named. */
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
  /** Add files to ask about; the receipt ids go with the next question. */
  attach: (documents: { relative_path: string; text: string }[], knowledgeBase = getActiveKnowledgeBase()) =>
    request<AttachResult>("/assistant/attachments", {
      method: "POST",
      headers: { "x-pheasant-knowledge-base": knowledgeBase },
      body: JSON.stringify({ documents, content_encoding: "base64", knowledge_base: knowledgeBase || null }),
    }),
  /** Whether an answer read before indexing stands, once the files are indexed. */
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
  /** Starter questions from each source's guide, each checked by a search. */
  suggestions: () =>
    request<{ knowledge_base: string; questions: SuggestedQuestion[] }>("/assistant/suggestions"),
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

  /**
   * The same answer, with each workflow step delivered as it completes.
   *
   * The agent loop can run for a while over a large index, so `onStep` fires
   * per stage (plan, retrieve, grade, …) and the promise resolves with the
   * finished answer. With an `answer_id` the region keeps the answer as it
   * forms, so a stream that breaks — a phone that slept, a page that sat in
   * the background — is not a failure: the answer the server went on writing
   * is collected instead (`collectAnswer`). Without one, a broken stream
   * fails like any other request.
   */
  chatStream: async (
    body: {
      question: string;
      session_id?: string | null;
      mode?: string;
      max_results?: number;
      source_name?: string | null;
      /** Several sources at once (the rail's "+ scope"); one means `source_name`. */
      source_names?: string[] | null;
      /** Several knowledge bases at once (native, composed, or task KBs). */
      knowledge_bases?: string[] | null;
      /** Negotiated capability enabling composed and task knowledge bases. */
      composition_v1?: boolean;
      /** The answer shape, pinned: knowledge, procedural or compose. */
      intent?: "knowledge" | "procedural" | "compose" | null;
      /** One file, or everything under one folder, of `source_name`. */
      path_prefix?: string | null;
      /** Live sources: null for the region's default, "exclude" or "only". */
      live?: "include" | "exclude" | "only" | null;
      /** Documents to leave out: names, `source/path`s or artifact ids. */
      exclude_documents?: string[] | null;
      /** What `@current` and `@dir` mean: the open file and folder, as `source/path`. */
      current_document?: string | null;
      current_directory?: string | null;
      /** Scope the answer to these kinds of source (repository, gdrive, …). */
      source_types?: string[] | null;
      exclude_source_types?: string[] | null;
      workflow?: string | null;
      options?: Record<string, unknown>;
      memory?: string | null;
      artifact_policy?: string | null;
      /** Saved artifacts as evidence: include (default), exclude, only. */
      artifacts?: string | null;
      /** Web research for this answer: auto (the region's default), fallback, always, off. */
      web?: string | null;
      /** Keep a composed answer as an artifact; unset follows the region's auto-save. */
      save?: boolean | null;
      /** The conversation this question belongs to: what a kept artifact is filed under. */
      conversation_id?: string | null;
      /** Earlier turns, oldest first: the region keeps no chat state. */
      history?: HistoryTurn[];
      depth?: AnswerDepth | null;
      visual?: "none" | "diagram" | "image" | null;
      /** Keep the answer under this id for an hour (8-64 of `A-Za-z0-9_-`). */
      answer_id?: string | null;
      /** Receipt ids from `attach`: files read now, before they are indexed. */
      attachments?: string[] | null;
      /** The answering and judgement model, by `GET /models` id; unset is the default. */
      model?: string | null;
      decision_model?: string | null;
      model_routing?: Partial<ModelRoutingPolicy> | null;
    },
    onStep: (step: WorkflowStep) => void,
    signal?: AbortSignal,
    /**
     * Called with the answer the moment its text exists, and again when a
     * visual the route asked for has been drawn — the server sends the text
     * first and the picture after, so the reader is not kept waiting for it.
     */
    onAnswer?: (answer: ChatAnswer) => void,
    /** Provisional answer text; the final answer event replaces this preview. */
    onDraft?: (delta: string) => void,
  ): Promise<ChatAnswer> => {
    // The stream's own abort, separate from the caller's: coming back to a
    // page that sat hidden ends a stream that may have silently died, and
    // collects the kept answer instead.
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
        // This body is JSON, so keep its content type. `requestHeaders` also
        // attaches the browser session's bearer token.
        headers: requestHeaders(),
        body: JSON.stringify(body),
        signal: stream.signal,
      });
      if (response.status === 401) signalApiAuthRequired();
      if (!response.ok || !response.body) {
        let detail = `${response.status} ${response.statusText}`;
        try {
          detail = errorDetail(await response.json(), detail);
        } catch {
          /* response had no JSON body */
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
        // SSE frames are separated by a blank line; a frame may arrive split
        // across chunks, so only complete ones are consumed.
        const frames = buffer.split("\n\n");
        buffer = frames.pop() ?? "";
        for (const frame of frames) {
          const line = frame.split("\n").find((l) => l.startsWith("data:"));
          if (!line) continue;
          const event = JSON.parse(line.slice(5).trim());
          if (event.type === "step") {
            steps += 1;
            onStep(event);
          } else if (event.type === "draft" && typeof event.delta === "string") {
            onDraft?.(event.delta);
          } else if (event.type === "answer") {
            answer = event.answer as ChatAnswer;
            onAnswer?.(answer);
          } else if (event.type === "visual" && answer !== null) {
            const current = answer as ChatAnswer;
            answer = { ...current, visual: event.visual, steps: event.steps ?? current.steps };
            onAnswer?.(answer);
          } else if (event.type === "error") throw new AnswerRefused(event.error);
        }
      }
      // A visual still pending when the stream closed was cut off with it.
      const pending = answer !== null && (answer as ChatAnswer).visual?.status === "pending";
      if (answer && !(pending && answerId)) return answer;
      if (!answerId) throw new Error("the answer stream closed before an answer arrived");
    } catch (error) {
      // The caller's own cancel, a refusal the region sent, and a request the
      // region turned away before streaming are answers, not lost streams.
      if (signal?.aborted || error instanceof AnswerRefused || error instanceof ApiError || !answerId) {
        throw error;
      }
    } finally {
      signal?.removeEventListener("abort", cancel);
      document.removeEventListener("visibilitychange", onVisibility);
    }
    return collectAnswer(answerId, { onStep, onAnswer, signal, steps, answer });
  },

  /** A grounded diagram of named passages, or the images they hold. */
  visualize: (body: {
    request: string;
    node_ids?: string[];
    kind?: string | null;
    session_id?: string | null;
    source_name?: string | null;
    /** The conversation it was asked in, so the usage trace files it there. */
    conversation_id?: string | null;
  }) =>
    request<VisualResponse>("/assistant/visual", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  /**
   * An indexed image as an object URL. Fetched rather than put in an `<img
   * src>` because an `<img>` cannot carry the API token a secured region
   * requires; the caller revokes the URL when it is done with it.
   */
  mediaObjectUrl: async (nodeId: string): Promise<string> => {
    const response = await fetch(`${API_BASE}/media${qs({ node_id: nodeId })}`, {
      headers: requestHeaders(),
    });
    if (response.status === 401) signalApiAuthRequired();
    if (!response.ok) throw new ApiError(`${response.status} ${response.statusText}`, response.status);
    return URL.createObjectURL(await response.blob());
  },
  /** The artifacts the region keeps: newest day first, then person. */
  artifacts: (params: { archived?: boolean; conversation_id?: string } = {}) => {
    const query = new URLSearchParams();
    if (params.archived) query.set("archived", "true");
    if (params.conversation_id) query.set("conversation_id", params.conversation_id);
    const suffix = query.toString();
    return request<{ artifacts: ArtifactSummary[] }>(`/artifacts${suffix ? `?${suffix}` : ""}`);
  },
  artifactSettings: () => request<ArtifactSettingsView>("/artifacts/settings"),
  /** The region's web research: off, fallback (when the knowledge base is thin) or always. */
  webResearch: (scope?: SettingScope) => request<WebResearchSettings>("/research/settings", scopedInit(scope)),
  configureWebResearch: (changes: Partial<WebResearchSettings["settings"]>, scope?: SettingScope) =>
    request<WebResearchSettings>("/research/settings", scopedWrite(changes, scope)),
  /** Which settings are workspace-wide and which a knowledge base may set for itself. */
  settingScopes: (knowledgeBase?: string | null) =>
    request<SettingScopes>(`/settings/scopes${qs({ knowledge_base: knowledgeBase ?? undefined })}`, {
      headers: { "x-pheasant-knowledge-base": "" },
    }),
  /** Disagreements answers found among cited sources (`GET /conflicts`). */
  conflicts: (params: { status?: "open" | "resolved" | "all"; limit?: number; offset?: number } = {}) =>
    request<ConflictPage>(`/conflicts${qs(params)}`),
  resolveConflict: (id: string, body: { action: "prefer" | "archive" | "dismiss"; side?: "a" | "b"; note?: string }) =>
    request<EvidenceConflict>(`/conflicts/${encodeURIComponent(id)}/resolve`, { method: "POST", body: JSON.stringify(body) }),
  /** The sensitive content guard: policy, findings and decisions (`/guard/*`). */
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
  /** Delete, archive or restore several artifacts at once, by id. */
  artifactsBulk: (action: "delete" | "archive" | "restore", ids: string[]) =>
    request<Record<string, unknown>>(`/artifacts/${action}`, { method: "POST", body: JSON.stringify({ ids }) }),
  artifact: (id: string) => request<Artifact>(`/artifacts/${encodeURIComponent(id)}`),
  /** Questions people keep asking that the knowledge base does not answer. */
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
  /** Ask a gap's question again now; it closes only if a new document answers it. */
  recheckGap: (id: string) =>
    request<{ closed: boolean; document: { source?: string; path?: string } | null; gap: KnowledgeGapDetail }>(
      `/gaps/${encodeURIComponent(id)}/recheck`,
      { method: "POST" },
    ),
  /** Say an answer did not answer the question; it joins (or opens) a gap at once. */
  markUnanswered: (interactionId: string, body: { question: string; session_id?: string; reason?: string }) =>
    request<{ recorded: boolean; feedback_id: string; gap: KnowledgeGap | null; new_gap?: boolean }>(
      `/interactions/${encodeURIComponent(interactionId)}/feedback`,
      { method: "POST", body: JSON.stringify({ verdict: "not_answered", ...body }) },
    ),
  /** Keep an answer the stream kept (by its `answer_id`) as a report. */
  saveArtifact: (body: {
    answer_id?: string;
    title?: string;
    markdown?: string;
    kind?: string;
    conversation_id?: string;
    turns?: { question: string; answer: unknown; answer_id?: string; visual?: unknown }[];
    /** A diagram drawn after the answer, kept in its place, and its own citations. */
    visual?: unknown;
    citations?: unknown[];
  }) =>
    request<Artifact & { visibility?: VisibilityToken }>("/artifacts", { method: "POST", body: JSON.stringify(body) }),
  /** Watch a question, the answer kept under `answer_id`, or an artifact (`services/watches.py`). */
  watch: (body: { question?: string; answer_id?: string; artifact_id?: string; conversation_id?: string | null }) =>
    request<Watch>("/watches", { method: "POST", body: JSON.stringify(body) }),
  watches: (state?: "active" | "paused") =>
    request<WatchList>(`/watches${state ? `?state=${state}` : ""}`),
  watchChanges: (id: string) => request<WatchChanges>(`/watches/${encodeURIComponent(id)}/changes`),
  /** Mark what is shown as seen, or pause and resume re-checking. */
  updateWatch: (id: string, changes: { state?: "active" | "paused"; seen?: boolean }) =>
    request<Watch>(`/watches/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(changes) }),
  unwatch: (id: string) =>
    request<{ status: string; unwatched: string[] }>(`/watches/${encodeURIComponent(id)}`, { method: "DELETE" }),
  watchNotices: () => request<{ notices: WatchNotice[]; unread: number }>("/watches/notices"),
  readWatchNotices: (ids?: string[]) =>
    request<{ unread: number }>("/watches/notices/read", { method: "POST", body: JSON.stringify(ids ? { ids } : {}) }),
  /** Vouch for a watched answer for 30, 90 or 180 days, or until its evidence changes (null). */
  verifyWatch: (id: string, days: number | null) =>
    request<{ artifact_id: string; verification: Verification }>(`/watches/${encodeURIComponent(id)}/verify`, {
      method: "POST",
      body: JSON.stringify({ days }),
    }),
  unverifyWatch: (id: string) =>
    request<{ removed: boolean }>(`/watches/${encodeURIComponent(id)}/verify`, { method: "DELETE" }),
  /** Who did what in this region, newest first (Admins; `services/audit.py`). */
  audit: (filters: AuditFilters, before?: string) =>
    request<AuditPage>(`/audit${qs({ ...filters, before, limit: 100 })}`),
  downloadAudit: (filters: AuditFilters, format: "csv" | "jsonl") =>
    saveDownload(`/audit/export${qs({ ...filters, format })}`, `audit-events.${format}`),
  /** The people in a pooled knowledge base (`services/kb_members.py`). */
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
  /** Hand a source to its owner (an email), or clear it with null. */
  setSourceOwner: (name: string, owner: string | null) =>
    request<{ source: string; owner: string | null }>(`/sources/${encodeURIComponent(name)}/owner`, {
      method: "PUT",
      body: JSON.stringify({ owner }),
    }),
  /** Re-read who each document is shared with, without re-reading its text. */
  refreshSourcePermissions: (name: string) =>
    request<{ source: string; job_id?: string; status?: string }>(
      `/sources/${encodeURIComponent(name)}/permissions/refresh`,
      { method: "POST" },
    ),
  deleteArtifact: (id: string) =>
    request<{ deleted: string; visibility?: VisibilityToken }>(`/artifacts/${encodeURIComponent(id)}`, { method: "DELETE" }),
  /**
   * A rendered, pheasant-styled document of the artifact or one file, as text
   * for a sandboxed `srcdoc` frame: fetched rather than put in an `src`,
   * because a frame cannot carry the API token.
   */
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
    if (!response.ok) throw new ApiError(`${response.status} ${response.statusText}`, response.status);
    return response.text();
  },
  /**
   * Save a whole source to disk (`GET /sources/{name}/export?download=true`),
   * as one file holding the whole tree. Only a selection past the server's
   * one-file ceiling comes back in more than one, and `X-Pheasant-Next-Offset`
   * names where the next one starts.
   * `onPart` reports each part as it lands, so the control can say how far it is.
   */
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
        throw new ApiError(detail ? String(detail) : `${response.status} ${response.statusText}`, response.status);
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
  /**
   * Start exporting a source (or one folder) as a background job:
   * `POST /sources/{name}/exports`. Idempotent: the same request over unchanged
   * content returns the job already running, or the finished one (`reused`).
   */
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
  /** Save a finished export job's file (`GET /jobs/{id}/download?part=n`). */
  downloadJobFile: async (jobId: string, part: number, fallbackName: string): Promise<string> => {
    const response = await fetch(
      `${API_BASE}/jobs/${encodeURIComponent(jobId)}/download${qs({ part })}`,
      { headers: requestHeaders(undefined, false) },
    );
    if (response.status === 401) signalApiAuthRequired();
    if (!response.ok) {
      const detail = await response.json().then((body) => body?.detail).catch(() => null);
      throw new ApiError(detail ? String(detail) : `${response.status} ${response.statusText}`, response.status);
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
  /** Save an export to disk: `zip`, `html`, `markdown`, or one `file` as written. */
  downloadArtifact: async (
    id: string,
    options: { format?: "zip" | "html" | "markdown"; file?: string | null } = {},
  ): Promise<void> => {
    const response = await fetch(
      `${API_BASE}/artifacts/${encodeURIComponent(id)}/export${qs({
        format: options.format,
        file: options.file ?? undefined,
      })}`,
      { headers: requestHeaders() },
    );
    if (response.status === 401) signalApiAuthRequired();
    if (!response.ok) throw new ApiError(`${response.status} ${response.statusText}`, response.status);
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
  /** An indexed image as MCP image content (`{data, mimeType}`), for the app bridge. */
  mediaBase64: async (nodeId: string): Promise<{ data: string; mimeType: string }> => {
    const response = await fetch(`${API_BASE}/media${qs({ node_id: nodeId })}`, {
      headers: requestHeaders(),
    });
    if (response.status === 401) signalApiAuthRequired();
    if (!response.ok) throw new ApiError(`${response.status} ${response.statusText}`, response.status);
    const blob = await response.blob();
    const dataUrl = await new Promise<string>((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.onerror = () => reject(reader.error ?? new Error("could not read the image"));
      reader.readAsDataURL(blob);
    });
    return { data: dataUrl.slice(dataUrl.indexOf(",") + 1), mimeType: blob.type || "image/png" };
  },
  /** One folder of a source, or with no source the sources themselves. */
  browse: (options: { source?: string | null; path?: string; offset?: number; limit?: number }) =>
    request<BrowseResponse>(
      `/documents/tree${qs({
        source_name: options.source ?? undefined,
        path: options.path || undefined,
        offset: options.offset || undefined,
        limit: options.limit,
      })}`,
    ),
  /** Every source's sync pipeline (`/sync/pipelines`): the Syncs page. */
  pipelines: () => request<PipelineList>("/sync/pipelines"),
  pipeline: (name: string) => request<PipelineDetail>(`/sync/pipelines/${encodeURIComponent(name)}`),
  configurePipeline: (name: string, settings: Partial<PipelineSettings>, syncNow = false) =>
    request<PipelineDetail>(`/sync/pipelines/${encodeURIComponent(name)}`, {
      method: "PATCH",
      body: JSON.stringify({ ...settings, sync_now: syncNow }),
    }),
  /** The region's default cadence for every source that sets none (null: every beat). */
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
  /** Activity's ingest monitor: lanes, freshness, link lag, unreadable items with fixes. */
  ingestMonitor: () => request<IngestMonitor>("/ingest/monitor"),
  /** An entity's card, filtered by the caller; 404 when none of it is visible. */
  entity: (params: { id?: string; name?: string }) => request<EntityCard>(`/entities${qs(params)}`),
  /** Live sources: other systems (an MCP server, a search API) asked at question time. */
  liveSources: () => request<LiveSourceList>("/live-sources"),
  registerLiveSource: (body: {
    name: string;
    endpoint: string;
    key?: string | null;
    connection?: string | null;
    description?: string | null;
    live?: Record<string, unknown>;
  }) => request<{ source: LiveSourceRow }>("/live-sources", { method: "POST", body: JSON.stringify(body) }),
  /** Turn live sources on or off, or set whether an unscoped search asks them. */
  updateLiveSettings: (changes: { enabled?: boolean; default?: "include" | "exclude" }) =>
    request<Record<string, unknown>>("/live-sources/settings", { method: "PUT", body: JSON.stringify(changes) }),
  /** Read one live result whole and index it as a document of its source. */
  keepLiveItem: (name: string, itemId: string) =>
    request<{ kept: { item_id: string; title?: string }; relative_path: string; source: string }>(
      `/live-sources/${encodeURIComponent(name)}/keep`,
      { method: "POST", body: JSON.stringify({ item_id: itemId }) },
    ),
  /** Add or remove a web collection's pages, keeping the rest. */
  editSourceUrls: (name: string, change: { add?: string[]; remove?: string[] }) =>
    request<{ status: string; urls: string[] }>(`/sources/${encodeURIComponent(name)}/urls`, {
      method: "POST",
      body: JSON.stringify(change),
    }),
  /** Remove documents from the index; they stay out of every sync until reinstated. */
  archiveDocuments: (documents: string[]) =>
    request<ArchiveResult>("/documents/archive", { method: "POST", body: JSON.stringify({ documents }) }),
  /** Remove whole folders (`source/path`): every document beneath each one. */
  archiveFolders: (folders: string[]) =>
    request<ArchiveResult>("/documents/archive", { method: "POST", body: JSON.stringify({ folders }) }),
  /** Let archived documents back in; their sources sync to index them again. */
  reinstateDocuments: (documents: string[]) =>
    request<ArchiveResult>("/documents/reinstate", { method: "POST", body: JSON.stringify({ documents }) }),
  /** The documents held out of the index, of one source (and folder). */
  archivedDocuments: (options: { source?: string | null; pathPrefix?: string | null }) =>
    request<ArchivedListing>(
      `/documents/archived${qs({
        source_name: options.source ?? undefined,
        path_prefix: options.pathPrefix || undefined,
      })}`,
    ),
  /** One document's content, classified for the viewer. */
  documentContent: (options: { source?: string | null; path: string; chunkId?: string | null }) =>
    request<DocumentContent>(
      `/documents/content${qs({
        path: options.path,
        source_name: options.source ?? undefined,
        chunk_id: options.chunkId ?? undefined,
      })}`,
    ),
  /**
   * A binary document's original bytes as an object URL (a PDF, an image, a
   * recording), for the browser's own viewer. Fetched, not linked, for the
   * same reason as `mediaObjectUrl`: an `<iframe>` cannot send the API token.
   * The blob is re-typed to the type the region declared, so the browser
   * never sniffs it into something else. The caller revokes the URL.
   */
  documentRawObjectUrl: async (options: {
    source?: string | null;
    path: string;
    mimeType: string;
  }): Promise<string> => {
    const response = await fetch(
      `${API_BASE}/documents/raw${qs({ path: options.path, source_name: options.source ?? undefined })}`,
      { headers: requestHeaders() },
    );
    if (response.status === 401) signalApiAuthRequired();
    if (!response.ok) throw new ApiError(`${response.status} ${response.statusText}`, response.status);
    const bytes = await response.arrayBuffer();
    return URL.createObjectURL(new Blob([bytes], { type: options.mimeType }));
  },
  /**
   * Where pdf.js reads a document's bytes itself: the URL and the headers
   * that authenticate it. pdf.js then asks for the byte ranges it needs while
   * the rest streams in, so a long PDF shows its first page (and the cited
   * one) once those ranges arrive rather than only after the whole file --
   * which on a phone was most of the wait.
   */
  documentRawSource: (options: { source?: string | null; path: string }) => ({
    url: new URL(
      `${API_BASE}/documents/raw${qs({ path: options.path, source_name: options.source ?? undefined })}`,
      window.location.href,
    ).href,
    headers: Object.fromEntries(requestHeaders(undefined, false).entries()),
  }),
  /**
   * A fetched web page's HTML as it was indexed, as text for a sandboxed
   * frame's `srcDoc`. Decoded as UTF-8, which is how the extractor read it.
   */
  documentPageHtml: async (options: { source?: string | null; path: string }): Promise<string> => {
    const response = await fetch(
      `${API_BASE}/documents/page${qs({ path: options.path, source_name: options.source ?? undefined })}`,
      { headers: requestHeaders() },
    );
    if (response.status === 401) signalApiAuthRequired();
    if (!response.ok) throw new ApiError(`${response.status} ${response.statusText}`, response.status);
    return new TextDecoder("utf-8").decode(await response.arrayBuffer());
  },
  /** The MCP App view, to host in a sandboxed frame exactly as an MCP host would. */
  knowledgeView: async (): Promise<string> => {
    const response = await fetch(`${API_BASE}/assistant/apps/knowledge-view`, {
      headers: requestHeaders(),
    });
    if (!response.ok) throw new ApiError(`${response.status} ${response.statusText}`, response.status);
    return response.text();
  },

  // Semantic search (embeddings)
  embeddings: () => request<EmbeddingsStatus>("/search/embeddings"),
  updateEmbeddings: (body: {
    enabled?: boolean;
    provider?: string;
    model?: string;
    base_url?: string;
    api_key_env?: string;
    /** `null` clears the override back to the model's own native size. */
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
  /** Embed already-indexed content without re-reading the sources. */
  rebuildVectors: (dropExisting = false) =>
    request<EmbeddingsStatus>(`/search/embeddings/reindex${qs({ drop_existing: dropExisting })}`, {
      method: "POST",
    }),

  // MCP
  mcpInfo: () => request<McpInfo>("/mcp/info"),

  // Identity: the shared token, or sign-in with Microsoft and personal keys.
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

  // Config
  getConfig: () => request<ConfigResponse>("/config"),
  putConfig: (body: { config?: Record<string, unknown>; yaml_text?: string }) =>
    request<{ status: string; restart_required: boolean }>("/config", {
      method: "PUT",
      body: JSON.stringify(body),
    }),

  // Uploads — supported files and ZIP archives become a real source.
  // Not `request()`: that sets a JSON content-type, and a multipart body
  // needs the browser to set its own boundary header.
  uploadDocuments: async (files: File[], sourceName = "uploads", knowledgeBase = getActiveKnowledgeBase()): Promise<UploadResponse> => {
    const form = new FormData();
    for (const file of files) form.append("files", file, uploadPath(file));
    form.append("source_name", sourceName);
    form.append("knowledge_base", knowledgeBase);
    form.append("sync_now", "true");
    form.append("wait", "false");
    const response = await fetch(`${API_BASE}/sources/upload`, {
      method: "POST",
      // Do not set Content-Type here: FormData needs the browser-generated
      // multipart boundary. The bearer token is still added by this helper.
      headers: requestHeaders({ "x-pheasant-knowledge-base": knowledgeBase }, false),
      body: form,
    });
    if (response.status === 401) signalApiAuthRequired();
    if (!response.ok) {
      let detail = `${response.status} ${response.statusText}`;
      try {
        detail = errorDetail(await response.json(), detail);
      } catch {
        /* no JSON body */
      }
      throw new Error(detail);
    }
    return (await response.json()) as UploadResponse;
  },

  /**
   * Upload in the background: an XHR, so the bytes' progress can be reported,
   * with `background=true`, so the server answers as soon as they are received
   * with an `upload` job that lands, registers and syncs them.
   */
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
          /* not JSON */
        }
        if (xhr.status >= 200 && xhr.status < 300) resolve(body as UploadAccepted);
        else reject(new Error(errorDetail(body, `${xhr.status} ${xhr.statusText}`)));
      };
      xhr.onerror = () => reject(new Error("The upload could not reach the server."));
      xhr.send(form);
    }),

  // A write's second receipt: searchable once its source's watermark passes it.
  waitVisible: (token: string, timeoutSeconds = 10, knowledgeBase = getActiveKnowledgeBase()) =>
    request<VisibilityAnswer>(`/visibility/wait${qs({ token, timeout_seconds: timeoutSeconds })}`,
      { headers: { "x-pheasant-knowledge-base": knowledgeBase } }),

  // Host paths — "can pheasant see this, and if not, exactly how do I fix it".
  hostPath: (path: string) => request<HostPathReport>(`/fs/host-path${qs({ path })}`),

  // Jobs
  jobs: (activeOnly = false) =>
    request<{ jobs: JobRecord[]; active_count: number }>(`/jobs${qs({ active: activeOnly })}`),
  job: (jobId: string, knowledgeBase = getActiveKnowledgeBase()) =>
    request<JobRecord>(`/jobs/${encodeURIComponent(jobId)}`, { headers: { "x-pheasant-knowledge-base": knowledgeBase } }),
  clearJob: (jobId: string) =>
    request<{ cleared: number }>(`/jobs/${encodeURIComponent(jobId)}`, { method: "DELETE" }),
  clearJobs: () => request<{ cleared: number }>("/jobs", { method: "DELETE" }),
  clearExtensionActivity: (itemId?: string) =>
    request<{ cleared: number }>(`/activity/extensions${qs({ item_id: itemId })}`, { method: "DELETE" }),

  // Retrieval tuning
  retrieval: () => request<RetrievalResponse>("/assistant/retrieval"),
  updateRetrieval: (body: Partial<RetrievalSettings> & { persist?: boolean }) =>
    request<RetrievalResponse & { changed: string[]; wrote_config: boolean }>(
      "/assistant/retrieval",
      { method: "PUT", body: JSON.stringify(body) },
    ),

  // Live config sections + knowledge-base identity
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

  // Agent memory (Step 33.10). These endpoints have existed since 33.1;
  // nothing in the UI had ever called them.
  artifactRecords: (params: { scope?: string; current_only?: boolean } = {}) =>
    request<MemoryListResponse>(`/artifacts/records${qs(params)}`),
  recordArtifact: (body: {
    text: string;
    scope?: string;
    subject?: string | null;
    supersedes?: string | null;
    tags?: string[];
    kind?: string;
    principal?: string | null;
    sync?: boolean;
  }) => request<MemoryWriteResponse>("/artifacts/records", { method: "POST", body: JSON.stringify(body) }),
  consolidateArtifacts: () =>
    request<MemoryConsolidateResponse>("/artifacts/consolidate", { method: "POST" }),
  // `type: memory` is deliberately absent from the generic source picker, so
  // this is the one way a person can turn memory on from the UI.
  enableArtifactRecords: () =>
    request<{ status: string; source: SourceRecord }>("/artifacts/records/enable", {
      method: "POST",
      body: JSON.stringify({}),
    }),

  // Formation candidates. These are NOT memories: nothing listed here is
  // retrievable, and nothing becomes retrievable until somebody promotes it.
  // That review step is what lets a region learn from how it is used without
  // a session's traffic quietly turning into knowledge.
  artifactCandidates: (params: { status?: string; rule_id?: string } = {}) =>
    request<MemoryCandidateListResponse>(`/artifacts/candidates${qs(params)}`),
  // Layers 2 and 3 of the review: the calls a proposal came from, and their
  // spans. Fetched per candidate, only when one is opened -- a hundred
  // proposals must not be a hundred evidence queries nobody asked for.
  artifactCandidateEvidence: (id: string) =>
    request<MemoryCandidateEvidence>(
      `/artifacts/candidates/${encodeURIComponent(id)}/evidence`,
    ),
  promoteArtifactCandidate: (id: string) =>
    request<{ candidate_id: string; record_id: string }>(
      `/artifacts/candidates/${encodeURIComponent(id)}/promote`,
      { method: "POST" },
    ),
  rejectArtifactCandidate: (id: string) =>
    request<{ candidate_id: string; rejected: boolean }>(
      `/artifacts/candidates/${encodeURIComponent(id)}/reject`,
      { method: "POST" },
    ),

  // Graph diagnostics + path finding (the full-screen workspace)
  graphDiagnostics: (top = 20) =>
    request<GraphDiagnostics>(`/graph/diagnostics${qs({ top })}`),
  graphPath: (source: string, target: string, maxDepth = 8) =>
    request<GraphPath>(`/graph/path${qs({ source, target, max_depth: maxDepth })}`),

  // The evaluation plane. `evaluationStatus` reads `/state` rather than a
  // process, which is why it keeps answering for a batch this replica did not
  // start and for one whose container has since been restarted.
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

  // The tuning plane. Same shape as the evaluation calls above, and for the
  // same reason: `tuningStatus` reads `/state`, so it keeps answering for a
  // batch this replica did not start and one whose container was restarted.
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
  // Experiment observability, served from /state rather than from a tracking
  // server: the parameter point, the score, the stage and the rationale are
  // already rows, so the sweep a reader wants is a query and not an export.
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
