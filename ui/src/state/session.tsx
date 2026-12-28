import { settled, type Part, type Talked } from "../agent/talkModel";
import { createContext, useContext, useEffect, useMemo, useReducer } from "react";
import type { ReactNode } from "react";
import type {
  AnswerDepth,
  ChatAnswer,
  GraphLink,
  GraphNode,
  HistoryTurn,
  ModelRoutingPolicy,
  VisualResponse,
} from "../api/types";
import { getActiveKnowledgeBase, onKnowledgeBaseChanged, setActiveConversation } from "../api/client";
import { NOISY_NODE_TYPES } from "../graph/graphStyles";
import { browseFile, browseFolder } from "./browserNavigation";
import { DEFAULT_DOCKED, DEFAULT_PANEL_TAB, isPanelTab } from "./panelTabs";
import type { PanelTab } from "./panelTabs";
import { toggledSource, withSources } from "./sourceScope";
import type { BrowserNavigation, BrowserState, OpenFile } from "./browserNavigation";

export type { BrowserNavigation, BrowserState, OpenFile } from "./browserNavigation";

export { DEFAULT_DOCKED, DEFAULT_PANEL_TAB, PANEL_TABS, PANEL_TAB_LABELS, isPanelTab } from "./panelTabs";
export type { PanelTab } from "./panelTabs";

export interface PathScope {
  source: string;
  path: string;
  kind: "folder" | "file";
}

export type TileId = "chat" | "panel" | "draft" | PanelTab;
export type TileColumn = "left" | "inner" | "center" | "right";
export type TileLayout = Record<TileColumn, TileId[]>;

export const TILE_COLUMNS: TileColumn[] = ["left", "inner", "center", "right"];

export const DEFAULT_TILE_LAYOUT: TileLayout = {
  left: [],
  inner: ["draft"],
  center: ["chat"],
  right: ["panel"],
};

export function newConversationId(): string {
  const random = globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  return `conv-${random.replace(/-/g, "").slice(0, 16)}`;
}

export interface ChatTurn {
  id: string;
  question: string;
  answerId?: string;
  answer?: ChatAnswer;
  error?: string;
  drawn?: VisualResponse;
  talk?: Talked;
  marked?: { pages: number };
}

export interface SessionState {
  sourceFilter: string | null;
  alsoSources: string[];
  pathScope: PathScope | null;
  sourceTypeFilter: string | null;
  hiddenTypes: string[];
  panelTab: PanelTab;
  artifactId: string | null;
  draftId: string | null;
  draftInFront: boolean;
  draftCollapsed: boolean;
  selectedId: string | null;
  centerId: string | null;
  depth: number;
  showAll: boolean;
  layout: GraphLayout;
  panelCollapsed: boolean;
  surfacedIds: string[];
  focusIds: string[];
  answer: ChatAnswer | null;
  workflow: string | null;
  turns: ChatTurn[];
  draft: string;
  contextFrom: number;
  conversationId: string;
  answerDepth: AnswerDepth | null;
  modelRouting: ModelRoutingPolicy | null;
  railWidth: number;
  panelWidth: number;
  innerWidth: number;
  browser: BrowserState;
  browserCollapsed: boolean;
  chatCollapsed: boolean;
  browserHeight: number;
  browserTreeWidth: number;
  tiles: TileLayout;
  docked: PanelTab[];
  tabCollapsed: Partial<Record<PanelTab, boolean>>;
  stackHeights: Partial<Record<TileColumn, number>>;
  excluded: string[];
}

export const DEFAULT_RAIL_WIDTH = 280;
export const DEFAULT_PANEL_WIDTH = 400;
export const DEFAULT_INNER_WIDTH = 560;

export const DEFAULT_BROWSER_HEIGHT = 420;
export const DEFAULT_TREE_WIDTH = 260;

export const DEFAULT_DEPTH = 2;
export const MIN_DEPTH = 1;
export const MAX_DEPTH = 6;

const INITIAL: SessionState = {
  sourceFilter: null,
  alsoSources: [],
  pathScope: null,
  sourceTypeFilter: null,
  hiddenTypes: NOISY_NODE_TYPES,
  panelTab: DEFAULT_PANEL_TAB,
  artifactId: null,
  draftId: null,
  draftInFront: false,
  draftCollapsed: false,
  selectedId: null,
  centerId: null,
  depth: DEFAULT_DEPTH,
  showAll: false,
  layout: "concentric",
  panelCollapsed: false,
  surfacedIds: [],
  focusIds: [],
  answer: null,
  workflow: null,
  turns: [],
  draft: "",
  contextFrom: 0,
  conversationId: newConversationId(),
  answerDepth: null,
  modelRouting: null,
  railWidth: DEFAULT_RAIL_WIDTH,
  panelWidth: DEFAULT_PANEL_WIDTH,
  innerWidth: DEFAULT_INNER_WIDTH,
  browser: { open: true, source: null, path: "", file: null },
  browserCollapsed: false,
  chatCollapsed: false,
  browserHeight: DEFAULT_BROWSER_HEIGHT,
  browserTreeWidth: DEFAULT_TREE_WIDTH,
  tiles: DEFAULT_TILE_LAYOUT,
  docked: DEFAULT_DOCKED,
  tabCollapsed: {},
  stackHeights: {},
  excluded: [],
};

export type SessionAction =
  | { type: "filter-source"; source: string | null }
  | { type: "toggle-source"; source: string }
  | { type: "select-sources"; sources: string[] }
  | { type: "clear-scope" }
  | { type: "set-path-scope"; scope: PathScope | null }
  | { type: "toggle-excluded"; document: string }
  | { type: "clear-excluded"; source?: string | null }
  | { type: "filter-source-type"; sourceType: string | null }
  | { type: "toggle-type"; nodeType: string }
  | { type: "open-tab"; tab: PanelTab }
  | { type: "select-node"; nodeId: string | null }
  | { type: "center-node"; nodeId: string }
  | { type: "set-depth"; depth: number }
  | { type: "show-all"; value: boolean }
  | { type: "set-layout"; layout: GraphLayout }
  | { type: "toggle-panel" }
  | { type: "clear-answer-filter" }
  | { type: "set-workflow"; workflow: string | null }
  | { type: "set-draft"; text: string }
  | { type: "ask"; id: string; question: string; answerId?: string }
  | { type: "open-artifact"; id: string | null }
  | { type: "open-draft"; id: string | null }
  | { type: "front-draft"; on: boolean }
  | { type: "toggle-draft-collapsed" }
  | { type: "answered"; id: string; answer: ChatAnswer }
  | { type: "ask-failed"; id: string; error: string }
  | { type: "talked"; id: string; talk: Talked }
  | { type: "talk-settled"; id: string; at: number; parts: Part[] }
  | { type: "marked"; id: string; marked: { pages: number } | null }
  | { type: "visual-drawn"; id: string; drawn: VisualResponse }
  | { type: "clear-view" }
  | { type: "new-conversation" }
  | { type: "switch-knowledge-base" }
  | { type: "new-topic" }
  | { type: "set-answer-depth"; depth: AnswerDepth | null }
  | { type: "set-model-routing"; routing: ModelRoutingPolicy | null }
  | { type: "set-pane-width"; pane: "rail" | "panel" | "inner" | "browser" | "tree"; width: number }
  | { type: "open-browser"; source: string | null; path?: string; within?: boolean }
  | { type: "open-file"; file: OpenFile; within?: boolean }
  | { type: "close-file" }
  | { type: "close-browser" }
  | { type: "toggle-browser-collapsed" }
  | { type: "toggle-chat-collapsed" }
  | { type: "move-tile"; tile: TileId; column: TileColumn; before: TileId | null }
  | { type: "dock-tab"; tab: PanelTab; before?: PanelTab | null }
  | { type: "undock-tab"; tab: PanelTab }
  | { type: "toggle-tab-collapsed"; tab: PanelTab }
  | { type: "reset-tiles" }
  | { type: "set-stack-height"; column: TileColumn; height: number };

export type GraphLayout = "auto" | "cose" | "concentric" | "breadthfirst" | "columns";

export const GRAPH_LAYOUTS: { value: GraphLayout; label: string }[] = [
  { value: "auto", label: "Automatic" },
  { value: "cose", label: "Force" },
  { value: "concentric", label: "Concentric" },
  { value: "breadthfirst", label: "Hierarchy" },
  { value: "columns", label: "Columns" },
];

const MAX_EXCLUDED = 50;

export function excludedInScope(
  excluded: string[],
  source: string | null,
  scope: PathScope | null,
): string[] {
  if (scope?.kind === "file") return [];
  const prefix = scope ? `${scope.source}/${scope.path}/` : source ? `${source}/` : "";
  return excluded.filter((d) => d.startsWith(prefix));
}

function clampDepth(depth: number): number {
  if (!Number.isFinite(depth)) return DEFAULT_DEPTH;
  return Math.min(MAX_DEPTH, Math.max(MIN_DEPTH, Math.round(depth)));
}

export function sessionReducer(state: SessionState, action: SessionAction): SessionState {
  switch (action.type) {
    case "filter-source":
      return {
        ...state,
        sourceFilter: action.source,
        alsoSources: [],
        pathScope: state.pathScope?.source === action.source ? state.pathScope : null,
      };
    case "toggle-source":
      return { ...state, ...toggledSource(state, action.source) };
    case "select-sources":
      return { ...state, ...withSources(action.sources) };
    case "clear-scope":
      return { ...state, ...withSources([]), sourceTypeFilter: null };
    case "toggle-excluded":
      return {
        ...state,
        excluded: state.excluded.includes(action.document)
          ? state.excluded.filter((d) => d !== action.document)
          : [...state.excluded, action.document].slice(-MAX_EXCLUDED),
      };
    case "clear-excluded":
      return {
        ...state,
        excluded: action.source
          ? state.excluded.filter((d) => !d.startsWith(`${action.source}/`))
          : [],
      };
    case "set-path-scope":
      return action.scope
        ? { ...state, pathScope: action.scope, sourceFilter: action.scope.source, alsoSources: [] }
        : { ...state, pathScope: null };
    case "filter-source-type":
      return { ...state, sourceTypeFilter: action.sourceType };
    case "toggle-type":
      return {
        ...state,
        hiddenTypes: state.hiddenTypes.includes(action.nodeType)
          ? state.hiddenTypes.filter((t) => t !== action.nodeType)
          : [...state.hiddenTypes, action.nodeType],
      };
    case "open-artifact":
      return action.id
        ? { ...state, artifactId: action.id }
        : { ...state, artifactId: null };
    case "open-draft":
      return { ...state, draftId: action.id, draftInFront: action.id !== null, draftCollapsed: false, ...(action.id ? { panelCollapsed: true } : {}) };
    case "front-draft":
      return state.draftInFront === action.on ? state : { ...state, draftInFront: action.on };
    case "toggle-draft-collapsed":
      return { ...state, draftCollapsed: !state.draftCollapsed };
    case "open-tab":
      return { ...state, panelTab: action.tab, ...unfoldTab(state, action.tab) };
    case "select-node":
      return {
        ...state,
        selectedId: action.nodeId,
        focusIds: action.nodeId ? [action.nodeId] : [],
      };
    case "toggle-panel":
      return { ...state, panelCollapsed: !state.panelCollapsed };
    case "set-layout":
      return { ...state, layout: action.layout };
    case "center-node":
      return {
        ...state,
        centerId: action.nodeId,
        selectedId: action.nodeId,
        focusIds: [action.nodeId],
        surfacedIds: [],
        showAll: false,
      };
    case "set-depth":
      return { ...state, depth: clampDepth(action.depth), showAll: false };
    case "show-all":
      return { ...state, showAll: action.value };
    case "clear-answer-filter":
      return { ...state, surfacedIds: [] };
    case "set-workflow":
      return { ...state, workflow: action.workflow };
    case "set-draft":
      return { ...state, draft: action.text };
    case "ask":
      return {
        ...state,
        draft: "",
        turns: [...state.turns, { id: action.id, question: action.question, answerId: action.answerId }],
      };
    case "answered": {
      const surfaced = surfacedFrom(action.answer);
      const browsed = browsedFrom(action.answer);
      const opened = browsed ? openBrowser(state, browsed.source, browsed.path, "link") : null;
      const firstAnswer = !state.turns.find((turn) => turn.id === action.id)?.answer;
      const open = (opened?.browser ?? state.browser).file;
      const viewing = open && removedBy(action.answer, open) ? null : open;
      const chunkId = firstAnswer && viewing ? citedChunkIn(viewing, action.answer) : null;
      return {
        ...state,
        ...(opened ?? {}),
        ...(chunkId && viewing
          ? { browser: { ...(opened?.browser ?? state.browser), file: { ...viewing, chunkId, anchor: null, asOf: action.answer.as_of?.instant ?? null } } }
          : open && !viewing
            ? { browser: { ...(opened?.browser ?? state.browser), file: null } }
            : {}),
        turns: state.turns.map((turn) =>
          turn.id === action.id ? { ...turn, answer: action.answer, error: undefined } : turn,
        ),
        answer: action.answer,
        surfacedIds: surfaced,
        centerId: surfaced[0] ?? state.centerId,
        focusIds: surfaced,
        showAll: false,
        ...(firstAnswer && action.answer.draft ? { draftId: action.answer.draft.id, draftInFront: true, draftCollapsed: false, panelCollapsed: true } : {}),
        ...(action.answer.artifact
          ? firstAnswer || state.artifactId === action.answer.artifact.id
            ? { artifactId: action.answer.artifact.id }
            : {}
          : {}),
      };
    }
    case "visual-drawn":
      return {
        ...state,
        turns: state.turns.map((turn) =>
          turn.id === action.id ? { ...turn, drawn: action.drawn } : turn,
        ),
      };
    case "talked":
      return { ...state, turns: state.turns.map((turn) => (turn.id === action.id ? { ...turn, talk: action.talk } : turn)) };
    case "talk-settled":
      return {
        ...state,
        turns: state.turns.map((turn) =>
          turn.id === action.id && turn.talk
            ? { ...turn, talk: { ...turn.talk, parts: settled(turn.talk.parts, action.at, action.parts) } }
            : turn,
        ),
      };
    case "marked":
      return { ...state, turns: state.turns.map((turn) => (turn.id === action.id ? { ...turn, marked: action.marked ?? undefined } : turn)) };
    case "ask-failed":
      return {
        ...state,
        turns: state.turns.map((turn) =>
          turn.id === action.id && !turn.answer ? { ...turn, error: action.error } : turn,
        ),
      };
    case "set-pane-width": {
      const width = Math.round(action.width);
      if (action.pane === "rail") return { ...state, railWidth: width };
      if (action.pane === "inner") return { ...state, innerWidth: width };
      if (action.pane === "browser") return { ...state, browserHeight: width };
      if (action.pane === "tree") return { ...state, browserTreeWidth: width };
      return { ...state, panelWidth: width };
    }
    case "open-browser":
      return {
        ...state,
        ...openBrowser(state, action.source, action.path ?? "", action.within ? "within" : "link"),
        ...showTaxonomy(state),
      };
    case "open-file":
      return {
        ...state,
        ...showTaxonomy(state),
        browser: browseFile(state.browser, action.file, action.within ? "within" : "link"),
        browserCollapsed: false,
      };
    case "close-file":
      return { ...state, browser: { ...state.browser, file: null } };
    case "close-browser":
      return {
        ...state,
        browser: { ...state.browser, open: false },
        panelTab: state.panelTab === "taxonomy" ? firstOpenTab(state.docked, false) : state.panelTab,
      };
    case "toggle-browser-collapsed":
      return { ...state, browserCollapsed: !state.browserCollapsed };
    case "toggle-chat-collapsed":
      return { ...state, chatCollapsed: !state.chatCollapsed };
    case "move-tile": {
      const docked = isPanelTab(action.tile) ? state.docked.filter((tab) => tab !== action.tile) : state.docked;
      return {
        ...state,
        tiles: moveTile(state.tiles, action.tile, action.column, action.before),
        docked,
        panelTab: docked.includes(state.panelTab) ? state.panelTab : firstOpenTab(docked, state.browser.open),
      };
    }
    case "undock-tab": {
      if (!state.docked.includes(action.tab)) return state;
      const column = TILE_COLUMNS.find((key) => state.tiles[key].includes("panel")) ?? "right";
      const after = state.tiles[column].indexOf("panel");
      const tiles = moveTile(state.tiles, action.tab, column, state.tiles[column][after + 1] ?? null);
      const docked = state.docked.filter((tab) => tab !== action.tab);
      return {
        ...state,
        tiles,
        docked,
        panelTab: docked.includes(state.panelTab) ? state.panelTab : firstOpenTab(docked, state.browser.open),
        ...unfoldTab({ ...state, docked }, action.tab),
      };
    }
    case "dock-tab": {
      const tiles = {} as TileLayout;
      for (const key of TILE_COLUMNS) tiles[key] = state.tiles[key].filter((id) => id !== action.tab);
      const rest = state.docked.filter((tab) => tab !== action.tab);
      const at = action.before ? rest.indexOf(action.before) : -1;
      const docked = at >= 0 ? [...rest.slice(0, at), action.tab, ...rest.slice(at)] : [...rest, action.tab];
      const browser = action.tab === "taxonomy" && !state.browser.open ? { ...state.browser, open: true } : state.browser;
      return { ...state, tiles, docked, browser, panelTab: action.tab, panelCollapsed: false };
    }
    case "toggle-tab-collapsed":
      if (action.tab === "taxonomy") return { ...state, browserCollapsed: !state.browserCollapsed };
      return { ...state, tabCollapsed: { ...state.tabCollapsed, [action.tab]: !state.tabCollapsed[action.tab] } };
    case "reset-tiles":
      return { ...state, tiles: DEFAULT_TILE_LAYOUT, docked: DEFAULT_DOCKED, stackHeights: {} };
    case "set-stack-height":
      return {
        ...state,
        stackHeights: { ...state.stackHeights, [action.column]: Math.round(action.height) },
      };
    case "clear-view":
      return {
        ...state,
        selectedId: null,
        focusIds: [],
        surfacedIds: [],
        centerId: null,
        depth: DEFAULT_DEPTH,
        showAll: false,
      };
    case "new-topic":
      return { ...state, contextFrom: state.turns.length, conversationId: newConversationId() };
    case "set-answer-depth":
      return { ...state, answerDepth: action.depth };
    case "set-model-routing":
      return { ...state, modelRouting: action.routing };
    case "new-conversation":
      return {
        ...state,
        turns: [],
        contextFrom: 0,
        conversationId: newConversationId(),
        draft: "",
        answer: null,
        surfacedIds: [],
        focusIds: [],
        selectedId: null,
        centerId: null,
        showAll: false,
        panelTab: DEFAULT_PANEL_TAB,
      };
    case "switch-knowledge-base":
      return {
        ...sessionReducer(state, { type: "new-conversation" }),
        sourceFilter: null,
        alsoSources: [],
        pathScope: null,
        sourceTypeFilter: null,
        excluded: [],
        artifactId: null,
        draftId: null,
        browser: { ...state.browser, source: null, path: "", file: null },
      };
    default:
      return state;
  }
}

export function firstOpenTab(docked: PanelTab[], browserOpen: boolean): PanelTab {
  return docked.find((tab) => tab !== "taxonomy" || browserOpen) ?? "node";
}

function unfoldTab(state: SessionState, tab: PanelTab): Partial<SessionState> {
  if (state.docked.includes(tab)) return { panelCollapsed: false };
  if (tab === "taxonomy") return { browserCollapsed: false };
  return { tabCollapsed: { ...state.tabCollapsed, [tab]: false } };
}

function showTaxonomy(state: SessionState): Partial<SessionState> {
  return state.docked.includes("taxonomy") ? { panelTab: "taxonomy", panelCollapsed: false } : {};
}

export function moveTile(
  layout: TileLayout,
  tile: TileId,
  column: TileColumn,
  before: TileId | null,
): TileLayout {
  if (tile === before) return layout;
  const next = {} as TileLayout;
  for (const key of TILE_COLUMNS) next[key] = layout[key].filter((id) => id !== tile);
  const target = next[column];
  const at = before ? target.indexOf(before) : -1;
  next[column] = at >= 0 ? [...target.slice(0, at), tile, ...target.slice(at)] : [...target, tile];
  return next;
}

function openBrowser(
  state: SessionState,
  source: string | null,
  path: string,
  how: BrowserNavigation,
): Pick<SessionState, "browser" | "browserCollapsed"> {
  return { browser: browseFolder(state.browser, source, path, how), browserCollapsed: false };
}

export function browsedFrom(answer: ChatAnswer): { source: string | null; path: string } | null {
  const inventory = answer.inventory;
  if (!inventory || inventory.action !== "taxonomy") return null;
  const result = inventory.result as { source?: string | null; path?: string };
  return { source: result.source ?? null, path: result.path ?? "" };
}

function removedBy(answer: ChatAnswer, file: OpenFile): boolean {
  return Boolean(
    answer.archive?.documents.some((document) => document.source_name === file.source && document.path === file.path),
  );
}

export function citedChunkIn(file: OpenFile, answer: ChatAnswer): string | null {
  const inFile = answer.citations
    .filter(
      (citation) =>
        citation.chunk_id &&
        citation.source_id === file.source &&
        citation.relative_path === file.path,
    )
    .sort((a, b) => Number(b.used) - Number(a.used) || a.index - b.index);
  return inFile[0]?.chunk_id ?? null;
}

export const MAX_HISTORY_TURNS = 6;

export function historyFor(state: Pick<SessionState, "turns" | "contextFrom">): HistoryTurn[] {
  return state.turns
    .slice(state.contextFrom)
    .filter((turn) => turn.answer && !turn.error)
    .slice(-MAX_HISTORY_TURNS)
    .map((turn) => {
      const quoted = (turn.answer?.citations ?? []).filter((citation) => citation.origin === "served" && citation.used);
      return { question: turn.question, answer: turn.answer?.answer ?? "", ...(quoted.length ? { citations: quoted } : {}) };
    });
}

function surfacedFrom(answer: ChatAnswer): string[] {
  const ordered = [
    ...answer.citations.map((citation) => citation.node_id).filter(Boolean),
    ...answer.focus_node_ids,
  ] as string[];
  return [...new Set(ordered)];
}

const STORAGE_KEY = "pheasant.workspace.v1";

const PERSISTED_KEYS = [
  "artifactId",
  "draftId",
  "draftInFront",
  "sourceFilter",
  "alsoSources",
  "pathScope",
  "sourceTypeFilter",
  "hiddenTypes",
  "depth",
  "panelTab",
  "workflow",
  "answerDepth",
  "railWidth",
  "panelWidth",
  "innerWidth",
  "panelCollapsed",
  "browser",
  "browserCollapsed",
  "chatCollapsed",
  "browserHeight",
  "browserTreeWidth",
  "excluded",
] as const;

function hydrate(): SessionState {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY);
    if (!raw) return INITIAL;
    const parsed = JSON.parse(raw) as Partial<SessionState> & { knowledgeBase?: string };
    const saved =
      typeof parsed.knowledgeBase === "string" && parsed.knowledgeBase !== (getActiveKnowledgeBase() ?? "")
        ? { ...parsed, sourceFilter: null, alsoSources: [], pathScope: null, sourceTypeFilter: null, excluded: [], artifactId: null, draftId: null, browser: undefined }
        : parsed;
    return {
      ...INITIAL,
      sourceFilter: saved.sourceFilter ?? INITIAL.sourceFilter,
      alsoSources:
        Array.isArray(saved.alsoSources) && saved.sourceFilter
          ? saved.alsoSources.filter((name): name is string => typeof name === "string")
          : INITIAL.alsoSources,
      pathScope: hydrateScope(saved.pathScope, saved.sourceFilter ?? null),
      sourceTypeFilter: saved.sourceTypeFilter ?? INITIAL.sourceTypeFilter,
      hiddenTypes: Array.isArray(saved.hiddenTypes) ? saved.hiddenTypes : INITIAL.hiddenTypes,
      depth: clampDepth(saved.depth ?? DEFAULT_DEPTH),
      panelTab: isPanelTab(saved.panelTab) ? saved.panelTab : INITIAL.panelTab,
      artifactId: typeof saved.artifactId === "string" ? saved.artifactId : null,
      draftId: typeof saved.draftId === "string" ? saved.draftId : null,
      draftInFront: saved.draftInFront === true && typeof saved.draftId === "string",
      panelCollapsed: saved.panelCollapsed === true,
      workflow: saved.workflow ?? INITIAL.workflow,
      answerDepth: saved.answerDepth ?? INITIAL.answerDepth,
      railWidth: Number(saved.railWidth) || DEFAULT_RAIL_WIDTH,
      panelWidth: Number(saved.panelWidth) || DEFAULT_PANEL_WIDTH,
      innerWidth: Number(saved.innerWidth) || DEFAULT_INNER_WIDTH,
      browser: hydrateBrowser(saved.browser),
      browserCollapsed: saved.browserCollapsed === true,
      chatCollapsed: saved.chatCollapsed === true,
      browserHeight: Number(saved.browserHeight) || DEFAULT_BROWSER_HEIGHT,
      browserTreeWidth: Number(saved.browserTreeWidth) || DEFAULT_TREE_WIDTH,
      excluded: Array.isArray(saved.excluded)
        ? saved.excluded.filter((d): d is string => typeof d === "string" && d.includes("/")).slice(-MAX_EXCLUDED)
        : [],
    };
  } catch {
    return INITIAL;
  }
}

function hydrateScope(saved: unknown, source: string | null): PathScope | null {
  if (!saved || typeof saved !== "object") return null;
  const value = saved as Partial<PathScope>;
  if (typeof value.source !== "string" || typeof value.path !== "string" || !value.path) return null;
  if (value.source !== source) return null;
  return { source: value.source, path: value.path, kind: value.kind === "file" ? "file" : "folder" };
}

function hydrateBrowser(saved: unknown): BrowserState {
  if (!saved || typeof saved !== "object") return INITIAL.browser;
  const value = saved as Partial<BrowserState>;
  const file =
    value.file && typeof value.file.source === "string" && typeof value.file.path === "string"
      ? { source: value.file.source, path: value.file.path }
      : null;
  return {
    open: value.open === true,
    source: typeof value.source === "string" ? value.source : null,
    path: typeof value.path === "string" ? value.path : "",
    file,
  };
}

interface SessionContextValue {
  state: SessionState;
  dispatch: (action: SessionAction) => void;
}

const SessionContext = createContext<SessionContextValue | null>(null);

export function SessionProvider({ children }: { children: ReactNode }) {
  const [state, dispatch] = useReducer(sessionReducer, undefined, hydrate);

  useEffect(() => {
    try {
      const persisted: Record<string, unknown> = {};
      for (const key of PERSISTED_KEYS) persisted[key] = state[key];
      persisted.knowledgeBase = getActiveKnowledgeBase() ?? "";
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify(persisted));
    } catch {
    }
  }, [state]);

  const hasTurns = state.turns.length > 0;
  useEffect(() => {
    setActiveConversation(hasTurns ? state.conversationId : null);
  }, [state.conversationId, hasTurns]);

  useEffect(() => onKnowledgeBaseChanged(() => dispatch({ type: "switch-knowledge-base" })), []);

  const value = useMemo(() => ({ state, dispatch }), [state]);
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useSession(): SessionContextValue {
  const context = useContext(SessionContext);
  if (!context) throw new Error("useSession must be used inside <SessionProvider>");
  return context;
}
